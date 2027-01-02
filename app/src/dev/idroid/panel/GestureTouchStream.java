// SPDX-License-Identifier: GPL-3.0-or-later

package dev.idroid.panel;

import android.view.MotionEvent;

import java.util.function.Consumer;

/** Merges window and monitor copies, including ROM redirects that cancel only one copy. */
final class GestureTouchStream {
    private static final int WINDOW = 0, MONITOR = 1;
    private static final int UNKNOWN = 0, ACTIVE = 1, CANCELED = 2;
    private final Consumer<MotionEvent> touch;
    private final int[] state = new int[2], step = new int[2];
    private long downTime = -1, eventTime;
    private int deviceId, deliveredStep, revision;
    private boolean finished = true;
    private MotionEvent last;

    GestureTouchStream(Consumer<MotionEvent> touch) { this.touch = touch; }

    void window(MotionEvent event) {
        MotionEvent display = MotionEvent.obtain(event);
        display.offsetLocation(event.getRawX() - event.getX(), event.getRawY() - event.getY());
        try { accept(WINDOW, display); }
        finally { display.recycle(); }
    }

    void monitor(MotionEvent event) { accept(MONITOR, event); }

    private void accept(int source, MotionEvent event) {
        int action = event.getActionMasked();
        long began = event.getDownTime();
        if (action == MotionEvent.ACTION_DOWN) {
            // The root pipe can trail several complete window gestures. Its old DOWN must
            // neither replay a completed gesture nor cancel the next finger already on glass.
            if (began < downTime || (began == downTime && event.getDeviceId() == deviceId && finished)) return;
            if (began != downTime || event.getDeviceId() != deviceId) {
                int expected = revision + 1;
                cancel();
                if (revision != expected) return;  // a cancellation callback stopped capture
                downTime = began;
                deviceId = event.getDeviceId();
                state[0] = state[1] = UNKNOWN;
                step[0] = step[1] = 0;
                deliveredStep = 0;
                eventTime = began;
                finished = false;
            }
            if (state[source] != UNKNOWN) return;
            state[source] = ACTIVE;
            if (last == null) deliver(event, 0);
            return;
        }
        if (finished || began != downTime || event.getDeviceId() != deviceId || state[source] != ACTIVE) return;
        if (action == MotionEvent.ACTION_CANCEL) {
            state[source] = CANCELED;
            if (state[1 - source] == CANCELED) cancel();
            // The other DOWN may still be in an independently scheduled input channel or
            // root pipe. A timeout cannot prove it absent: wait for that copy, a new DOWN
            // or the explicit cancellation on focus/session loss.
            return;
        }
        if (action == MotionEvent.ACTION_POINTER_DOWN || action == MotionEvent.ACTION_POINTER_UP
                || action == MotionEvent.ACTION_UP) step[source]++;
        else if (action != MotionEvent.ACTION_MOVE) return;
        int next = step[source];
        // Pointer transitions have an ordinal as well as a timestamp: multiple transitions
        // can share one millisecond, and the two channels can batch MOVE samples differently.
        // Android's resampled MOVE can be newer than the following physical pointer change
        // or UP. Timestamps deduplicate MOVE copies; they must never reject a new transition.
        if (next < deliveredStep || (next == deliveredStep
                && (action != MotionEvent.ACTION_MOVE || event.getEventTime() <= eventTime))) return;
        if (next > deliveredStep + 1) return;
        deliver(event, next);
    }

    private void deliver(MotionEvent event, int next) {
        // Replaying overlapping history from the other channel moves the guest finger back
        // in time. Keep untouched batches; at an overlap use its newest sample only.
        MotionEvent sample = last != null && event.getHistorySize() > 0
                && event.getHistoricalEventTime(0) <= eventTime ? MotionEvent.obtainNoHistory(event) : event;
        if (last != null) last.recycle();
        deliveredStep = next;
        eventTime = Math.max(eventTime, event.getEventTime());
        boolean up = event.getActionMasked() == MotionEvent.ACTION_UP;
        last = up ? null : MotionEvent.obtain(sample);
        if (up) finished = true;
        try { touch.accept(sample); }
        finally { if (sample != event) sample.recycle(); }
    }

    void cancel() {
        revision++;
        finished = true;
        MotionEvent canceled = last;
        last = null;
        if (canceled != null) {
            canceled.setAction(MotionEvent.ACTION_CANCEL);
            try { touch.accept(canceled); }
            finally { canceled.recycle(); }
        }
    }
}
