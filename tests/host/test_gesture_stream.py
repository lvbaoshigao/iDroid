# SPDX-License-Identifier: GPL-3.0-or-later
"""Replay independent window/monitor scheduling against the production touch merger."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
STUBS = {
    "android/view/MotionEvent.java": """package android.view;
        public class MotionEvent {
            public static final int ACTION_DOWN=0,ACTION_UP=1,ACTION_MOVE=2,ACTION_CANCEL=3,ACTION_POINTER_DOWN=5,ACTION_POINTER_UP=6;
            public static int live; public final long began,time; public final int device;
            public int action,flags=17; public float x,y,rawX,rawY; public long[] history=new long[0];
            public int[] pointers={7}; private boolean recycled;
            public MotionEvent(long began,long time,int action,int device) {
                live++; this.began=began; this.time=time; this.action=action; this.device=device;
                x=rawX=610; y=rawY=2710-(time-began)*10;
            }
            public static MotionEvent obtain(MotionEvent e) {
                MotionEvent copy=new MotionEvent(e.began,e.time,e.action,e.device);
                copy.x=e.x; copy.y=e.y; copy.rawX=e.rawX; copy.rawY=e.rawY; copy.flags=e.flags;
                copy.history=e.history.clone(); copy.pointers=e.pointers.clone(); return copy;
            }
            public static MotionEvent obtainNoHistory(MotionEvent e) { MotionEvent copy=obtain(e); copy.history=new long[0]; return copy; }
            public long getDownTime() { return began; } public long getEventTime() { return time; }
            public int getDeviceId() { return device; } public int getActionMasked() { return action & 255; }
            public void setAction(int value) { action=value; }
            public float getX() { return x; } public float getY() { return y; }
            public float getRawX() { return rawX; } public float getRawY() { return rawY; }
            public void offsetLocation(float dx,float dy) { x+=dx; y+=dy; }
            public int getHistorySize() { return history.length; } public long getHistoricalEventTime(int index) { return history[index]; }
            public void recycle() { if(recycled) throw new AssertionError("double recycle"); recycled=true; live--; }
        }""",
}

REPLAY = r"""package dev.idroid.panel;
import android.view.MotionEvent;
import java.util.*;

public final class GestureStreamReplay {
    static void check(boolean ok,String message) { if(!ok) throw new AssertionError(message); }
    static MotionEvent event(long began,int action,long time) { return new MotionEvent(began,time,action,6); }
    static final class Capture {
        final List<MotionEvent> events=new ArrayList<>();
        final GestureTouchStream stream=new GestureTouchStream(e -> events.add(MotionEvent.obtain(e)));
        void send(int source,MotionEvent event) {
            if(source==0) stream.window(event); else stream.monitor(event);
            event.recycle();
        }
        void send(int source,long began,int action,long time) { send(source,event(began,action,time)); }
        void actions(int... expected) {
            check(events.size()==expected.length,"wrong event count: "+events.size()+" expected "+expected.length);
            for(int i=0;i<expected.length;i++) check(events.get(i).getActionMasked()==expected[i],"wrong action at "+i);
        }
        void close() { stream.cancel(); for(MotionEvent e:events) e.recycle(); check(MotionEvent.live==0,"event leak"); }
    }
    static void interleave(int[] schedule,int at,int windows,int monitors,List<int[]> output) {
        if(windows==0 && monitors==0) { output.add(schedule.clone()); return; }
        if(windows>0) { schedule[at]=0; interleave(schedule,at+1,windows-1,monitors,output); }
        if(monitors>0) { schedule[at]=1; interleave(schedule,at+1,windows,monitors-1,output); }
    }
    static void redirectSchedules(boolean redirectMonitor) {
        // One side gets DOWN/CANCEL; the surviving copy includes two-finger transitions
        // sharing one millisecond. All FIFO interleavings must yield exactly one full swipe.
        int[] full={0,2,5,2,6,1}; long[] times={100,110,110,120,120,130};
        List<int[]> schedules=new ArrayList<>(); interleave(new int[8],0,2,6,schedules);
        for(int[] schedule:schedules) {
            Capture c=new Capture(); int broken=0,healthy=0;
            for(int source:schedule) {
                int index=healthy;
                boolean bad=source==0; int action=bad ? (broken++==0 ? 0 : 3) : full[healthy];
                long time=bad ? (broken==1 ? 100 : 105) : times[healthy++];
                MotionEvent sample=event(100,action,time);
                if(!bad && index>=2 && index<=4) sample.pointers=new int[]{7,12};
                if(!bad && (action==5 || action==6)) sample.action|=1<<8;
                c.send(redirectMonitor ? 1-source : source,sample);
            }
            c.actions(full);
            check(c.events.get(2).action==(5|1<<8) && c.events.get(4).action==(6|1<<8)
                    && c.events.get(3).pointers[1]==12,"multi-pointer action index or IDs changed");
            c.close();
        }
    }
    static void duplicates() {
        List<int[]> schedules=new ArrayList<>(); interleave(new int[6],0,3,3,schedules);
        int[] full={0,2,1};
        for(int[] schedule:schedules) {
            Capture c=new Capture(); int[] cursor={0,0};
            for(int source:schedule) { int i=cursor[source]++; c.send(source,100,full[i],100+i*10); }
            c.actions(full); c.close();
        }
    }
    static void delayedPipe() {
        Capture c=new Capture();
        for(int i=0;i<50;i++) {
            long began=100+i*40;
            c.send(0,began,0,began); c.send(0,began,2,began+10); c.send(0,began,1,began+20);
        }
        c.send(0,2100,0,2100);
        for(int i=0;i<50;i++) {
            long began=100+i*40;
            c.send(1,began,0,began); c.send(1,began,2,began+10); c.send(1,began,i%2==0 ? 3 : 1,began+20);
        }
        check(c.events.size()==151,"late monitor restarted or canceled a new swipe");
        c.send(0,2100,3,2101); c.send(1,2100,0,2100);
        c.send(1,2100,2,2110); c.send(1,2100,1,2120);
        check(c.events.size()==153 && c.events.get(152).getActionMasked()==1,"next gesture lost its monitor suffix");
        c.close();
    }
    static void historiesAndCoordinates() {
        Capture c=new Capture(); MotionEvent down=event(100,0,100); down.x-=10; down.y-=20;
        c.send(0,down); check(c.events.get(0).x==610 && c.events.get(0).y==2710,"window offset lost");
        c.send(1,100,0,100); c.send(0,100,2,110);
        MotionEvent overlap=event(100,2,130); overlap.history=new long[]{105,120}; overlap.pointers=new int[]{7};
        c.send(1,overlap); MotionEvent received=c.events.get(2);
        check(received.getHistorySize()==0 && received.time==130 && received.flags==17 && received.pointers[0]==7,
                "overlap replayed stale history or lost pointer metadata");
        MotionEvent fresh=event(100,2,150); fresh.history=new long[]{135,140}; c.send(1,fresh);
        check(c.events.get(3).getHistorySize()==2,"fresh history discarded");
        c.send(0,100,3,151); c.send(1,100,1,160); c.actions(0,2,2,2,1); c.close();
    }
    static void cancellations() {
        Capture c=new Capture(); c.send(0,100,0,100); c.send(1,100,0,100);
        c.send(0,100,3,105); c.send(1,100,3,105); c.actions(0,3);
        c.send(0,100,1,110); c.send(1,100,2,110); c.actions(0,3); c.close();
        c=new Capture(); c.send(1,100,0,100); c.send(1,100,3,110); c.actions(0);
        c.stream.cancel(); c.actions(0,3); c.close();
        c=new Capture(); c.send(1,100,0,100); c.send(1,100,3,110); c.send(0,100,0,100);
        c.actions(0); c.send(0,100,1,400); c.actions(0,1); c.close();
        // A pilfer can cancel the window before its monitor copy traverses a busy pipe.
        // Elapsed time alone cannot end that still-valid gesture.
        c=new Capture(); c.send(0,100,0,100); c.send(0,100,3,105);
        c.send(1,100,0,100); c.send(1,100,2,500); c.send(1,100,1,600); c.actions(0,2,1); c.close();
        c=new Capture(); c.send(0,100,0,100); c.stream.cancel();
        c.send(1,100,0,100); c.send(1,100,1,110); c.actions(0,3);
        c.send(1,200,0,200); c.send(1,200,1,210); c.actions(0,3,0,1); c.close();
    }
    static void reentrantStop() {
        final GestureTouchStream[] stream=new GestureTouchStream[1]; List<Integer> actions=new ArrayList<>();
        stream[0]=new GestureTouchStream(e -> { actions.add(e.getActionMasked()); if(e.getActionMasked()==0) stream[0].cancel(); });
        MotionEvent down=event(100,0,100); stream[0].monitor(down); down.recycle();
        MotionEvent up=event(100,1,110); stream[0].monitor(up); up.recycle();
        check(actions.equals(Arrays.asList(0,3)),"reentrant stop retained a finger");
        check(MotionEvent.live==0,"reentrant event leak");
    }
    static void resampling() {
        // AOSP InputConsumer may predict a MOVE past a subsequent physical sample.
        Capture c=new Capture(); c.send(0,100,0,100); c.send(1,100,0,100); c.send(1,100,3,105);
        c.send(0,100,2,130); c.send(0,100,1,129); c.actions(0,2,1); c.close();
        c=new Capture(); c.send(0,100,0,100); c.send(1,100,0,100); c.send(0,100,2,130);
        c.send(0,100,5,129); c.send(1,100,5,129); c.send(1,100,2,128);
        c.send(0,100,6,129); c.send(1,100,6,129); c.send(1,100,1,129);
        c.actions(0,2,5,6,1); c.close();
    }
    public static void main(String[] args) {
        redirectSchedules(false); redirectSchedules(true); duplicates(); delayedPipe();
        historiesAndCoordinates(); cancellations(); reentrantStop(); resampling();
        System.out.println("PASS: reordered channels, repeated swipes, redirects, pointers and cancellation");
    }
}
"""


class GestureStreamTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("javac") and shutil.which("java"), "requires JDK")
    def test_window_and_monitor_handover(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            sources = []
            for name, source in {**STUBS, "dev/idroid/panel/GestureStreamReplay.java": REPLAY}.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("// SPDX-License-Identifier: GPL-3.0-or-later\n" + source, encoding="utf-8")
                sources.append(str(path))
            sources.append(str(ROOT / "app/src/dev/idroid/panel/GestureTouchStream.java"))
            subprocess.run(["javac", "--release", "8", "-encoding", "UTF-8", "-d", str(root), *sources],
                           check=True, timeout=30)
            subprocess.run(["java", "-cp", str(root), "dev.idroid.panel.GestureStreamReplay"],
                           check=True, timeout=10)


if __name__ == "__main__":
    unittest.main()
