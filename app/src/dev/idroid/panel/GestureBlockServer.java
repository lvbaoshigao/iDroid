// SPDX-License-Identifier: GPL-3.0-or-later

package dev.idroid.panel;

import android.annotation.SuppressLint;
import android.os.Binder;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.Parcel;
import android.os.Process;
import android.os.ServiceManager;
import android.os.SystemClock;
import android.system.Os;
import android.view.InputEvent;
import android.view.InputEventReceiver;
import android.view.InputMonitor;
import android.view.MotionEvent;

import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.io.IOException;
import java.lang.reflect.Method;

import org.lsposed.hiddenapibypass.HiddenApiBypass;

/**
 * Opt-in UID-0 input monitor. AOSP InputManager.monitorGestureInput / InputMonitor.pilferPointers
 * observe the Android-calibrated touch stream and request ownership from other recognizers.
 * IStatusBarService disableForUser/disable2ForUser use this process's own death-tracked Binder
 * token; neither global settings nor another caller's restrictions are changed.
 *
 * API origins: frameworks/base core/java/android/{hardware/input/InputManager,view/InputMonitor,
 * app/StatusBarManager}.java and core/java/com/android/internal/statusbar/IStatusBarService.aidl.
 * See docs/android-gesture-blocking.md for the Google sources and lifecycle contract.
 */
@SuppressLint({"PrivateApi", "NewApi", "BlockedPrivateApi", "DiscouragedPrivateApi"})
public final class GestureBlockServer {
    private final DataOutputStream out = new DataOutputStream(System.out);
    private final IBinder token = new Binder();
    private final Object statusBar;
    private final Method disable, disable2;
    private final int flags, flags2, userId, displayId;
    private InputMonitor monitor;
    private InputEventReceiver receiver;
    private int session;
    private volatile long heartbeat = SystemClock.uptimeMillis();
    private volatile long operationSince;

    private GestureBlockServer(int userId, int displayId) throws Exception {
        this.userId = userId;
        this.displayId = displayId;
        Class<?> stub = Class.forName("com.android.internal.statusbar.IStatusBarService$Stub");
        IBinder service = ServiceManager.getService("statusbar");
        if (service == null) throw new IOException("Status bar service unavailable");
        statusBar = stub.getMethod("asInterface", IBinder.class).invoke(null, service);
        Class<?> api = Class.forName("com.android.internal.statusbar.IStatusBarService");
        disable = api.getMethod("disableForUser", int.class, IBinder.class, String.class, int.class);
        disable2 = api.getMethod("disable2ForUser", int.class, IBinder.class, String.class, int.class);
        // Pilfering races other gesture recognizers, especially on rapid successive swipes.
        // Keep Home/Recents disabled as well. ROMs may redirect that stream to the window;
        // GestureTouchStream merges it with the monitor instead of losing the guest gesture.
        flags = flags("DISABLE_EXPAND", "DISABLE_HOME", "DISABLE_RECENT", "DISABLE_BACK", "DISABLE_SEARCH",
                "DISABLE_NOTIFICATION_ICONS", "DISABLE_NOTIFICATION_ALERTS", "DISABLE_SYSTEM_INFO", "DISABLE_CLOCK");
        flags2 = flags("DISABLE2_QUICK_SETTINGS", "DISABLE2_NOTIFICATION_SHADE", "DISABLE2_SYSTEM_ICONS");
    }

    private static int flags(String... names) throws Exception {
        Class<?> manager = Class.forName("android.app.StatusBarManager");
        int result = 0;
        for (String name : names) result |= manager.getField(name).getInt(null);
        return result;
    }

    private void restrict(boolean block) throws Exception {
        disable.invoke(statusBar, block ? flags : 0, token, "dev.idroid.panel", userId);
        disable2.invoke(statusBar, block ? flags2 : 0, token, "dev.idroid.panel", userId);
    }

    private void setSession(int next) throws Exception {
        closeMonitor();
        session = 0;
        if (next > 0) {
            Object input;
            try {
                input = Class.forName("android.hardware.input.InputManagerGlobal").getMethod("getInstance").invoke(null);
            } catch (ClassNotFoundException e) {
                input = Class.forName("android.hardware.input.InputManager").getMethod("getInstance").invoke(null);
            }
            monitor = (InputMonitor) input.getClass().getMethod("monitorGestureInput", String.class, int.class)
                    .invoke(input, "iDroid gestures", displayId);
            receiver = new InputEventReceiver(monitor.getInputChannel(), Looper.myLooper()) {
                private boolean capturing;

                @Override public void onInputEvent(InputEvent event) {
                    boolean handled = false;
                    operationSince = SystemClock.uptimeMillis();
                    try {
                        if (event instanceof MotionEvent && GestureBlockProtocol.capturesSource(event.getSource())) {
                            MotionEvent motion = (MotionEvent) event;
                            if (motion.getActionMasked() == MotionEvent.ACTION_DOWN) {
                                // AOSP applies this to later pointers in the same gesture too.
                                // Extra asynchronous requests can arrive during the next swipe.
                                monitor.pilferPointers();
                                capturing = true;
                            }
                            if (capturing) {
                                Parcel parcel = Parcel.obtain();
                                try {
                                    motion.writeToParcel(parcel, 0);
                                    GestureBlockProtocol.writeEvent(out, session, parcel.marshall());
                                    out.flush();
                                } finally {
                                    parcel.recycle();
                                }
                                handled = true;
                                if (motion.getActionMasked() == MotionEvent.ACTION_UP
                                        || motion.getActionMasked() == MotionEvent.ACTION_CANCEL) capturing = false;
                            }
                        }
                    } catch (Exception e) {
                        e.printStackTrace(System.err);
                        System.exit(1);  // process death releases the input monitor and status bar token
                    } finally {
                        try { finishInputEvent(event, handled); }
                        finally { operationSince = 0; }
                    }
                }
            };
            restrict(true);
            session = next;
        } else {
            restrict(false);
        }
        out.writeInt(GestureBlockProtocol.APPLIED);
        out.writeInt(session);
        out.flush();
    }

    private void closeMonitor() {
        if (receiver != null) { receiver.dispose(); receiver = null; }
        if (monitor != null) { monitor.dispose(); monitor = null; }
    }

    private void run() throws IOException {
        Handler main = new Handler(Looper.myLooper());
        Thread watchdog = new Thread(() -> {
            while (true) {
                SystemClock.sleep(500);
                long now = SystemClock.uptimeMillis(), busy = operationSince;
                if (now - heartbeat > GestureBlockProtocol.LEASE_MS
                        || (busy != 0 && now - busy > GestureBlockProtocol.LEASE_MS)) System.exit(0);
            }
        }, "idroid-gestures-lease");
        watchdog.setDaemon(true);
        watchdog.start();
        Thread commands = new Thread(() -> {
            try (DataInputStream in = new DataInputStream(System.in)) {
                while (true) {
                    int next = in.readInt();
                    heartbeat = SystemClock.uptimeMillis();
                    if (next == GestureBlockProtocol.HEARTBEAT) continue;
                    if (next < 0) throw new IOException("Invalid gesture session");
                    main.post(() -> {
                        operationSince = SystemClock.uptimeMillis();
                        try { setSession(next); }
                        catch (Exception e) { e.printStackTrace(System.err); System.exit(1); }
                        finally { operationSince = 0; }
                    });
                }
            } catch (IOException e) {
                // Closing the app's pipe (including a crash) always restores Android input.
                System.exit(0);
            }
        }, "idroid-gestures-commands");
        commands.setDaemon(true);
        out.writeInt(GestureBlockProtocol.READY);
        out.flush();
        commands.start();
        try { Looper.loop(); }
        finally {
            closeMonitor();
            try { restrict(false); } catch (Exception ignored) { }
        }
    }

    public static void main(String[] args) {
        if (Os.getuid() != 0 || args.length != 2) System.exit(1);
        try {
            HiddenApiBypass.addHiddenApiExemptions("");
            Process.setThreadPriority(Process.THREAD_PRIORITY_DISPLAY);
            Looper.prepareMainLooper();
            int userId = Integer.parseInt(args[0]), displayId = Integer.parseInt(args[1]);
            if (userId < 0 || displayId < 0) throw new IllegalArgumentException("Invalid user/display");
            new GestureBlockServer(userId, displayId).run();
        } catch (Exception e) {
            e.printStackTrace(System.err);
            System.exit(1);
        }
    }
}
