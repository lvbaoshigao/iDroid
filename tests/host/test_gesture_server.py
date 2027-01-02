# SPDX-License-Identifier: GPL-3.0-or-later
"""Replay capture restrictions and ROM redirects; the app merges the surviving window copy."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
STUBS = {
    "android/annotation/SuppressLint.java": "package android.annotation; public @interface SuppressLint { String[] value(); }",
    "android/os/IBinder.java": "package android.os; public interface IBinder { }",
    "android/os/Binder.java": "package android.os; public class Binder implements IBinder { }",
    "android/os/ServiceManager.java": """package android.os;
        public class ServiceManager {
            public static IBinder getService(String name) { return "statusbar".equals(name) ? new Binder() : null; }
        }""",
    "android/os/Looper.java": """package android.os; public class Looper {
        private static final Looper MAIN=new Looper();
        public static Looper myLooper() { return MAIN; }
        public static void prepareMainLooper() { } public static void loop() { }
    }""",
    "android/os/Handler.java": """package android.os; public class Handler {
        public Handler(Looper looper) { } public boolean post(Runnable work) { work.run(); return true; }
    }""",
    "android/os/SystemClock.java": """package android.os; public class SystemClock {
        public static long uptimeMillis() { return System.nanoTime()/1000000; }
        public static void sleep(long time) { throw new AssertionError("watchdog is outside this replay"); }
    }""",
    "android/os/Process.java": """package android.os; public class Process {
        public static final int THREAD_PRIORITY_DISPLAY=-4; public static void setThreadPriority(int priority) { }
    }""",
    "android/system/Os.java": "package android.system; public class Os { public static int getuid() { return 0; } }",
    "org/lsposed/hiddenapibypass/HiddenApiBypass.java": """package org.lsposed.hiddenapibypass;
        public class HiddenApiBypass { public static boolean addHiddenApiExemptions(String... names) { return true; } }""",
    "android/os/Parcel.java": """package android.os; public class Parcel {
        public static int live; public byte[] bytes; private boolean recycled;
        public static Parcel obtain() { live++; return new Parcel(); }
        public byte[] marshall() { return bytes.clone(); }
        public void recycle() { if(recycled) throw new AssertionError("double recycle"); recycled=true; live--; }
    }""",
    "android/app/StatusBarManager.java": """package android.app;
        // Public constant values from AOSP StatusBarManager/View. No framework implementation.
        public class StatusBarManager {
            public static final int DISABLE_EXPAND=0x00010000, DISABLE_NOTIFICATION_ICONS=0x00020000,
                DISABLE_NOTIFICATION_ALERTS=0x00040000, DISABLE_SYSTEM_INFO=0x00100000, DISABLE_HOME=0x00200000,
                DISABLE_BACK=0x00400000, DISABLE_CLOCK=0x00800000, DISABLE_RECENT=0x01000000, DISABLE_SEARCH=0x02000000,
                DISABLE2_QUICK_SETTINGS=1, DISABLE2_SYSTEM_ICONS=2, DISABLE2_NOTIFICATION_SHADE=4;
        }""",
    "com/android/internal/statusbar/IStatusBarService.java": """package com.android.internal.statusbar;
        import android.os.IBinder; import java.util.*;
        public interface IStatusBarService {
            void disableForUser(int flags,IBinder token,String pkg,int user);
            void disable2ForUser(int flags,IBinder token,String pkg,int user);
            class Stub { public static IStatusBarService asInterface(IBinder binder) { return Service.INSTANCE; } }
            class Service implements IStatusBarService {
                public static final Service INSTANCE=new Service();
                public final Map<IBinder,Integer> first=new HashMap<>(),second=new HashMap<>();
                public IBinder helperToken; public int helperUser;
                private void put(Map<IBinder,Integer> values,int flags,IBinder token,String pkg,int user) {
                    if("dev.idroid.panel".equals(pkg)) {
                        if(helperToken!=null && (helperToken!=token || helperUser!=user))
                            throw new AssertionError("restriction owner changed");
                        helperToken=token; helperUser=user;
                    }
                    if(flags==0) values.remove(token); else values.put(token,flags);
                }
                public void disableForUser(int flags,IBinder token,String pkg,int user) { put(first,flags,token,pkg,user); }
                public void disable2ForUser(int flags,IBinder token,String pkg,int user) { put(second,flags,token,pkg,user); }
                public int flags() { int flags=0; for(int value:first.values()) flags|=value; return flags; }
            }
        }""",
    "android/view/InputEvent.java": """package android.view; public class InputEvent {
        private final int source; public InputEvent(int source) { this.source=source; }
        public int getSource() { return source; }
    }""",
    "android/view/MotionEvent.java": """package android.view;
        public class MotionEvent extends InputEvent {
            public static final int ACTION_DOWN=0,ACTION_UP=1,ACTION_MOVE=2,ACTION_CANCEL=3,ACTION_POINTER_DOWN=5,ACTION_POINTER_UP=6;
            public final int action,pointers,serial;
            public MotionEvent(int source,int action,int pointers,int serial) {
                super(source); this.action=action; this.pointers=pointers; this.serial=serial;
            }
            public int getActionMasked() { return action & 255; }
            public void writeToParcel(android.os.Parcel parcel,int flags) {
                parcel.bytes=java.nio.ByteBuffer.allocate(16).putInt(getSource()).putInt(action).putInt(pointers).putInt(serial).array();
            }
        }""",
    "android/view/InputChannel.java": """package android.view; public class InputChannel { public InputEventReceiver receiver; }""",
    "android/view/InputEventReceiver.java": """package android.view;
        public abstract class InputEventReceiver {
            public boolean disposed; public int finished,handled; private final InputChannel channel;
            public InputEventReceiver(InputChannel channel,android.os.Looper looper) { this.channel=channel; channel.receiver=this; }
            public abstract void onInputEvent(InputEvent event);
            public void finishInputEvent(InputEvent event,boolean handled) { finished++; if(handled) this.handled++; }
            public void dispose() { disposed=true; channel.receiver=null; }
        }""",
    "android/view/InputMonitor.java": """package android.view;
        public class InputMonitor {
            public final InputChannel channel=new InputChannel(); public boolean disposed; public int pilfers;
            public InputChannel getInputChannel() { return channel; }
            public void pilferPointers() { if(disposed) throw new AssertionError("disposed monitor"); pilfers++; }
            public void dispose() { disposed=true; }
            public void emit(InputEvent event) {
                if(disposed || channel.receiver==null) throw new AssertionError("inactive input channel");
                channel.receiver.onInputEvent(event);
            }
            public void bottomGesture(MotionEvent... events) {
                // Recorded ROM contract: disabled Home/Recents redirects DOWN to the app
                // and cancels ordinary SPY monitors before their pilfer request runs.
                int flags=com.android.internal.statusbar.IStatusBarService.Service.INSTANCE.flags();
                if((flags & (android.app.StatusBarManager.DISABLE_HOME | android.app.StatusBarManager.DISABLE_RECENT))!=0) {
                    emit(events[0]);
                    emit(new MotionEvent(events[0].getSource(),MotionEvent.ACTION_CANCEL,1,-1));
                } else { for(MotionEvent event:events) emit(event); }
            }
        }""",
    "android/hardware/input/InputManagerGlobal.java": """package android.hardware.input;
        public class InputManagerGlobal {
            private static final InputManagerGlobal INSTANCE=new InputManagerGlobal();
            public static android.view.InputMonitor latest; public static int display;
            public static InputManagerGlobal getInstance() { return INSTANCE; }
            public android.view.InputMonitor monitorGestureInput(String name,int displayId) {
                if(!"iDroid gestures".equals(name)) throw new AssertionError("monitor name changed");
                display=displayId; latest=new android.view.InputMonitor(); return latest;
            }
        }""",
}

REPLAY = r"""package dev.idroid.panel;
import android.app.StatusBarManager;
import android.hardware.input.InputManagerGlobal;
import android.os.*;
import android.view.*;
import com.android.internal.statusbar.IStatusBarService.Service;
import java.io.*;
import java.lang.reflect.*;
import java.nio.ByteBuffer;
import java.util.*;

public final class GestureServerReplay {
    static final int TOUCH=0x1002,STYLUS=0x4002,MOUSE=0x2002;
    static final ByteArrayOutputStream output=new ByteArrayOutputStream();
    static void check(boolean ok,String message) { if(!ok) throw new AssertionError(message); }
    static void session(Object helper,int session) throws Exception {
        Method method=GestureBlockServer.class.getDeclaredMethod("setSession",int.class);
        method.setAccessible(true); method.invoke(helper,session);
        DataInputStream input=new DataInputStream(new ByteArrayInputStream(output.toByteArray()));
        check(input.readInt()==GestureBlockProtocol.APPLIED && input.readInt()==session && input.available()==0,
                "capture acknowledgment did not match the requested session"); output.reset();
    }
    static List<Integer> frames(int session,MotionEvent... expected) throws Exception {
        DataInputStream input=new DataInputStream(new ByteArrayInputStream(output.toByteArray()));
        List<Integer> actions=new ArrayList<>();
        for(MotionEvent event:expected) {
            check(input.readInt()==GestureBlockProtocol.MOTION && input.readInt()==session,
                    "touch used the wrong session");
            byte[] parcel=GestureBlockProtocol.readEvent(input);
            check(parcel.length==16,"event parcel was changed");
            ByteBuffer data=ByteBuffer.wrap(parcel);
            check(data.getInt()==event.getSource() && data.getInt()==event.action
                    && data.getInt()==event.pointers && data.getInt()==event.serial,
                    "touch was canceled, reordered, duplicated or lost pointer metadata");
            actions.add(event.action);
        }
        check(input.available()==0,"unexpected extra touch event");
        check(Parcel.live==0,"event parcel leaked"); output.reset(); return actions;
    }
    static MotionEvent event(int source,int action,int pointers,int serial) {
        return new MotionEvent(source,action,pointers,serial);
    }
    public static void main(String[] args) throws Exception {
        Service bar=Service.INSTANCE; IBinder other=new Binder();
        bar.disableForUser(StatusBarManager.DISABLE_NOTIFICATION_ALERTS,other,"other.owner",10);
        PrintStream console=System.out; Object helper;
        try {
            System.setOut(new PrintStream(output));
            Constructor<?> constructor=GestureBlockServer.class.getDeclaredConstructor(int.class,int.class);
            constructor.setAccessible(true); helper=constructor.newInstance(10,3);
        } finally { System.setOut(console); }
        session(helper,7);
        InputMonitor first=InputManagerGlobal.latest; InputEventReceiver receiver=first.channel.receiver;
        check(InputManagerGlobal.display==3 && bar.helperUser==10,"wrong display or Android user");
        check((bar.first.get(bar.helperToken)&StatusBarManager.DISABLE_EXPAND)!=0,"notification expansion was left enabled");
        int shades=StatusBarManager.DISABLE2_QUICK_SETTINGS | StatusBarManager.DISABLE2_NOTIFICATION_SHADE;
        check((bar.second.get(bar.helperToken)&shades)==shades,"control center restrictions were lost");
        int navigation=StatusBarManager.DISABLE_HOME | StatusBarManager.DISABLE_RECENT;
        check((bar.first.get(bar.helperToken)&navigation)==navigation,"Home/Recents can escape a delayed pilfer");
        first.emit(event(TOUCH,MotionEvent.ACTION_MOVE,1,0));
        first.emit(event(MOUSE,MotionEvent.ACTION_DOWN,1,0));
        check(output.size()==0 && first.pilfers==0 && receiver.finished==2 && receiver.handled==0,
                "orphaned moves or mouse input were captured");
        MotionEvent[] bottom={event(TOUCH,0,1,1),event(TOUCH,2,1,2),event(TOUCH,5,2,3),
                event(TOUCH,2,2,4),event(TOUCH,6,2,5),event(TOUCH,1,1,6)};
        first.bottomGesture(bottom);
        frames(7,bottom[0],event(TOUCH,MotionEvent.ACTION_CANCEL,1,-1));
        check(first.pilfers==1 && receiver.finished==4 && receiver.handled==2,"redirected stream was not finished");
        // Other frameworks retain the monitor stream. Both paths use the same restrictions;
        // GestureTouchStream's separate replay covers the window copy on redirected ROMs.
        for(MotionEvent event:bottom) first.emit(event);
        frames(7,bottom);
        check(first.pilfers==2,"capture must request ownership once per gesture");
        check(receiver.finished==10 && receiver.handled==8,"captured input was not finished once");
        first.emit(event(TOUCH,MotionEvent.ACTION_MOVE,1,7));
        frames(7);
        MotionEvent[] canceled={event(STYLUS,0,1,8),event(STYLUS,2,1,9),event(STYLUS,3,1,10)};
        for(MotionEvent event:canceled) first.emit(event);
        first.emit(event(STYLUS,MotionEvent.ACTION_MOVE,1,11));
        frames(7,canceled);
        check(first.pilfers==3,"stylus gesture was not claimed exactly once");
        session(helper,8);
        InputMonitor second=InputManagerGlobal.latest; InputEventReceiver secondReceiver=second.channel.receiver;
        check(first.disposed && receiver.disposed && second!=first,"session replacement leaked its input channel");
        check((bar.first.get(bar.helperToken)&navigation)==navigation,"new session lost navigation restrictions");
        MotionEvent[] next={event(TOUCH,0,1,12),event(TOUCH,1,1,13)};
        second.bottomGesture(next); frames(8,next[0],event(TOUCH,MotionEvent.ACTION_CANCEL,1,-1));
        session(helper,0);
        check(second.disposed && secondReceiver.disposed,"restoring navigation left capture alive");
        check(!bar.first.containsKey(bar.helperToken) && !bar.second.containsKey(bar.helperToken),
                "restoring navigation retained this helper's restrictions");
        check(bar.first.size()==1 && bar.first.get(other)==StatusBarManager.DISABLE_NOTIFICATION_ALERTS,
                "restoring navigation changed another owner's restrictions");
        session(helper,0);
        check(Parcel.live==0,"session cleanup leaked event parcels");
        System.out.println("PASS: bottom stream, pointer ownership, source filtering and restriction cleanup");
    }
}
"""


class GestureServerTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("javac") and shutil.which("java"), "requires JDK")
    def test_capture_policy_and_lifecycle(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            sources = []
            for name, source in {**STUBS, "dev/idroid/panel/GestureServerReplay.java": REPLAY}.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("// SPDX-License-Identifier: GPL-3.0-or-later\n" + source, encoding="utf-8")
                sources.append(str(path))
            for name in ("GestureBlockServer", "GestureBlockProtocol"):
                sources.append(str(ROOT / "app/src/dev/idroid/panel" / (name + ".java")))
            subprocess.run(["javac", "--release", "8", "-encoding", "UTF-8", "-d", str(root), *sources],
                           check=True, timeout=30)
            subprocess.run(["java", "-cp", str(root), "dev.idroid.panel.GestureServerReplay"],
                           check=True, timeout=10)


if __name__ == "__main__":
    unittest.main()
