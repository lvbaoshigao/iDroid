// SPDX-License-Identifier: GPL-3.0-or-later

package dev.idroid.panel;

import android.app.Activity;
import android.content.Context;
import android.content.SharedPreferences;
import android.os.Handler;
import android.os.Looper;
import android.os.Parcel;
import android.os.Process;
import android.util.Log;
import android.view.KeyEvent;
import android.view.MotionEvent;
import android.widget.Toast;

import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.util.concurrent.CopyOnWriteArraySet;
import java.util.function.Consumer;

/** Foreground-only root gesture capture, with a configurable volume-key recovery shortcut. */
final class GestureBlocker {
    static final String ENABLED = "block-android-gestures";
    static final String SHORTCUT = "android-gesture-shortcut";
    static final String COUNT = "android-gesture-press-count";
    private static final CopyOnWriteArraySet<GestureBlocker> live = new CopyOnWriteArraySet<>();

    private final Activity activity;
    private final SharedPreferences prefs;
    private final Runnable changed;
    private final Consumer<MotionEvent> touch;
    private final Handler main = new Handler(Looper.getMainLooper());
    private final GestureToggleKeys keys = new GestureToggleKeys();
    private final SharedPreferences.OnSharedPreferenceChangeListener preferences = (p, key) -> {
        if (ENABLED.equals(key) || SHORTCUT.equals(key) || COUNT.equals(key)) main.post(() -> {
            keys.cancel();
            reconcile();
        });
    };
    private boolean focused, stopped, armed, blocked, launching;
    private int generation, nextSession, requested;
    private Helper helper;
    private Runnable startupTimeout;
    private Toast toast;

    GestureBlocker(Activity activity, Runnable changed, Consumer<MotionEvent> touch) {
        this.activity = activity;
        this.changed = changed;
        this.touch = touch;
        prefs = prefs(activity);
        armed = enabled(activity);
        prefs.registerOnSharedPreferenceChangeListener(preferences);
        live.add(this);
    }

    private static SharedPreferences prefs(Context c) {
        return c.getSharedPreferences("panel", Context.MODE_PRIVATE);
    }

    static boolean enabled(Context c) { return prefs(c).getBoolean(ENABLED, false); }

    static int shortcut(Context c) {
        int mode = prefs(c).getInt(SHORTCUT, GestureToggleKeys.BOTH);
        return mode >= GestureToggleKeys.BOTH && mode <= GestureToggleKeys.DOWN ? mode : GestureToggleKeys.BOTH;
    }

    static int count(Context c) {
        return GestureToggleKeys.clampCount(shortcut(c), prefs(c).getInt(COUNT, GestureToggleKeys.DEFAULT_COUNT));
    }

    static void setShortcut(Context c, int mode) {
        if (mode < GestureToggleKeys.BOTH || mode > GestureToggleKeys.DOWN) return;
        prefs(c).edit().putInt(SHORTCUT, mode).putInt(COUNT,
                GestureToggleKeys.clampCount(mode, count(c))).apply();
    }

    /** An explicit change in Settings arms/disarms the shortcut as well as capture. */
    static void setEnabled(Context c, boolean on) {
        if (on && !HostPrivilege.hasSuBinary()) {
            Toast.makeText(c, R.string.android_gestures_root_required, Toast.LENGTH_LONG).show();
            return;
        }
        SharedPreferences.Editor edit = prefs(c).edit().putBoolean(ENABLED, on);
        if (on) edit.putBoolean(MainActivity.PIN_SCREEN, false);
        edit.apply();
        for (GestureBlocker g : live) {
            g.armed = on;
            g.keys.cancel();
            g.reconcile();
        }
    }

    static boolean blocking() {
        for (GestureBlocker g : live) if (g.blocked) return true;
        return false;
    }

    boolean isBlocked() { return blocked; }

    /** Only the selected two-button shortcut reserves iOS's usual screenshot chord. */
    boolean reservesVolumeChord() { return focused && armed && shortcut(activity) == GestureToggleKeys.BOTH; }

    void volumeKey(KeyEvent e) {
        if (!focused || !armed || (e.getAction() != KeyEvent.ACTION_DOWN && e.getAction() != KeyEvent.ACTION_UP)) return;
        keys.configure(shortcut(activity), count(activity));
        int remaining = keys.handle(e.getKeyCode() == KeyEvent.KEYCODE_VOLUME_UP,
                e.getAction() == KeyEvent.ACTION_DOWN, e.getRepeatCount() != 0, e.isCanceled(), e.getEventTime());
        if (remaining < 0) return;
        boolean restore = enabled(activity);
        if (remaining > 0) {
            show(activity.getString(restore ? R.string.android_gestures_restore_progress
                    : R.string.android_gestures_block_progress, remaining));
        } else {
            // Keep the shortcut armed after it restores navigation, so the same sequence blocks again.
            prefs.edit().putBoolean(ENABLED, !restore).apply();
            reconcile();
            show(activity.getString(restore ? R.string.android_gestures_restored : R.string.android_gestures_blocking));
        }
    }

    void focus(boolean focused) {
        if (this.focused != focused) keys.cancel();
        this.focused = focused;
        reconcile();
    }

    private boolean wanted() { return !stopped && focused && enabled(activity); }

    private void reconcile() {
        if (!wanted()) {
            closeHelper();
            return;
        }
        armed = true;
        if (activity instanceof MainActivity) ((MainActivity) activity).unpinIfPinned();
        if (helper == null) {
            if (!launching) start();
        } else if (helper.ready && requested == 0) {
            requested = ++nextSession;
            if (!helper.send(requested)) fail(helper);
        }
    }

    private void setBlocked(boolean block) {
        if (blocked == block) return;
        blocked = block;
        changed.run();
    }

    private void show(String text) {
        if (toast != null) toast.cancel();
        toast = Toast.makeText(activity, text, Toast.LENGTH_SHORT);
        toast.show();
    }

    private void start() {
        launching = true;
        int mine = ++generation;
        int display = ExternalDisplay.activityDisplayId(activity);
        // APK paths can contain shell metacharacters: quote the entire value for su -c.
        String apk = activity.getApplicationInfo().sourceDir.replace("'", "'\\''");
        String command = "CLASSPATH='" + apk + "' /system/bin/app_process /system/bin "
                + "--nice-name=idroid-gestures dev.idroid.panel.GestureBlockServer "
                + (Process.myUid() / 100000) + " " + display;
        new Thread(() -> {
            Helper started = null;
            try { started = new Helper(new ProcessBuilder("su", "-c", command).start()); }
            catch (IOException e) { Log.w("iDroid", "Cannot start root gesture capture", e); }
            Helper h = started;
            main.post(() -> {
                if (mine != generation || !wanted()) {
                    if (h != null) h.close();
                    return;
                }
                launching = false;
                if (h == null) { fail(null); return; }
                helper = h;
                new Thread(() -> read(h), "idroid-gestures").start();
                new Thread(() -> drainErrors(h), "idroid-gestures-log").start();
                heartbeat.run();
                if (helper != h) return;
                startupTimeout = () -> {
                    if (helper == h && !h.ready) fail(h);
                };
                main.postDelayed(startupTimeout, 30000);
            });
        }, "idroid-gestures-start").start();
    }

    private final Runnable heartbeat = new Runnable() {
        @Override public void run() {
            Helper h = helper;
            if (h == null) return;
            if (!h.send(GestureBlockProtocol.HEARTBEAT)) { fail(h); return; }
            main.postDelayed(this, 1000);
        }
    };

    private void read(Helper h) {
        try (DataInputStream in = new DataInputStream(h.process.getInputStream())) {
            if (in.readInt() != GestureBlockProtocol.READY) throw new IOException("Gesture helper not ready");
            main.post(() -> {
                if (helper != h) return;
                h.ready = true;
                clearStartupTimeout();
                reconcile();
            });
            while (true) {
                int type = in.readInt(), session = in.readInt();
                if (type == GestureBlockProtocol.APPLIED) {
                    main.post(() -> {
                        if (helper != h || requested != session || !wanted()) return;
                        setBlocked(session > 0);
                        if (blocked) show(activity.getString(R.string.android_gestures_blocked));
                    });
                } else if (type == GestureBlockProtocol.MOTION) {
                    byte[] bytes = GestureBlockProtocol.readEvent(in);
                    Parcel parcel = Parcel.obtain();
                    MotionEvent event;
                    try {
                        parcel.unmarshall(bytes, 0, bytes.length);
                        parcel.setDataPosition(0);
                        event = MotionEvent.CREATOR.createFromParcel(parcel);
                    } finally {
                        parcel.recycle();
                    }
                    main.post(() -> {
                        try {
                            if (helper == h && blocked && requested == session && wanted()) touch.accept(event);
                        } finally { event.recycle(); }
                    });
                } else {
                    throw new IOException("Invalid gesture helper response");
                }
            }
        } catch (IOException | RuntimeException e) {
            if (!h.closed) Log.w("iDroid", "Root gesture capture ended", e);
        } finally {
            h.close();
            main.post(() -> { if (helper == h) fail(h); });
        }
    }

    private static void drainErrors(Helper h) {
        try (InputStream in = h.process.getErrorStream()) {
            byte[] buffer = new byte[1024];
            for (int n; (n = in.read(buffer)) >= 0; ) {
                if (n > 0) Log.w("iDroid", new String(buffer, 0, n, java.nio.charset.StandardCharsets.UTF_8));
            }
        } catch (IOException ignored) { }
    }

    private void fail(Helper h) {
        if (helper != h) return;
        closeHelper();
        armed = false;
        keys.cancel();
        prefs.edit().putBoolean(ENABLED, false).apply();
        show(activity.getString(R.string.android_gestures_failed));
    }

    private void closeHelper() {
        ++generation;
        launching = false;
        main.removeCallbacks(heartbeat);
        clearStartupTimeout();
        requested = 0;
        if (helper != null) { helper.close(); helper = null; }
        setBlocked(false);
    }

    private void clearStartupTimeout() {
        if (startupTimeout != null) main.removeCallbacks(startupTimeout);
        startupTimeout = null;
    }

    void stop() {
        stopped = true;
        keys.cancel();
        prefs.unregisterOnSharedPreferenceChangeListener(preferences);
        live.remove(this);
        closeHelper();
        if (toast != null) toast.cancel();
    }

    private static final class Helper {
        final java.lang.Process process;
        final DataOutputStream out;
        boolean ready;
        volatile boolean closed;

        Helper(java.lang.Process process) {
            this.process = process;
            out = new DataOutputStream(process.getOutputStream());
        }

        synchronized boolean send(int session) {
            if (closed) return false;
            try { out.writeInt(session); out.flush(); return true; }
            catch (IOException e) { return false; }
        }

        synchronized void close() {
            if (closed) return;
            closed = true;
            try { out.close(); } catch (IOException ignored) { }
            process.destroy();
        }
    }
}
