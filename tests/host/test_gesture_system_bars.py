# SPDX-License-Identifier: GPL-3.0-or-later
"""Compile the real system-bar owner and exercise surface control, cancellation and release."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET


ROOT = Path(__file__).resolve().parents[2]
STUBS = {
    "android/annotation/TargetApi.java": "package android.annotation; public @interface TargetApi { int value(); }",
    "android/graphics/Color.java": "package android.graphics; public class Color { public static final int TRANSPARENT=0; }",
    "android/graphics/Insets.java": "package android.graphics; public class Insets { }",
    "android/os/Build.java": "package android.os; public class Build { public static class VERSION { public static int SDK_INT=30; } }",
    "android/os/CancellationSignal.java": "package android.os; public class CancellationSignal { public boolean canceled; public void cancel() { canceled=true; } }",
    "android/view/View.java": """package android.view;
        public class View {
            public final java.util.List<Runnable> posted=new java.util.ArrayList<>();
            public void removeCallbacks(Runnable r) { posted.remove(r); }
            public boolean post(Runnable r) { posted.add(r); return true; }
            public void drain() { java.util.List<Runnable> list=new java.util.ArrayList<>(posted); posted.clear(); for (Runnable r:list) r.run(); }
        }""",
    "android/view/WindowManager.java": """package android.view;
        public class WindowManager { public static class LayoutParams {
            public static final int FLAG_TRANSLUCENT_STATUS=1, FLAG_TRANSLUCENT_NAVIGATION=2, FLAG_DRAWS_SYSTEM_BAR_BACKGROUNDS=4;
            public int flags=19;
        } }""",
    "android/view/Window.java": """package android.view;
        public class Window {
            public int status=11, navigation=22, divider=33;
            public boolean statusContrast=true, navigationContrast=true;
            public final WindowManager.LayoutParams attrs=new WindowManager.LayoutParams();
            public final View decor=new View();
            public final WindowInsetsController insets=new WindowInsetsController();
            public int getStatusBarColor() { return status; }
            public int getNavigationBarColor() { return navigation; }
            public int getNavigationBarDividerColor() { return divider; }
            public boolean isStatusBarContrastEnforced() { return statusContrast; }
            public boolean isNavigationBarContrastEnforced() { return navigationContrast; }
            public void setStatusBarColor(int color) { status=color; }
            public void setNavigationBarColor(int color) { navigation=color; }
            public void setNavigationBarDividerColor(int color) { divider=color; }
            public void setStatusBarContrastEnforced(boolean on) { statusContrast=on; }
            public void setNavigationBarContrastEnforced(boolean on) { navigationContrast=on; }
            public WindowManager.LayoutParams getAttributes() { return attrs; }
            public void setFlags(int flags,int mask) { attrs.flags=(attrs.flags & ~mask) | (flags & mask); }
            public WindowInsetsController getInsetsController() { return insets; }
            public View getDecorView() { return decor; }
        }""",
    "android/view/WindowInsets.java": """package android.view;
        public class WindowInsets { public static class Type {
            public static int statusBars() { return 1; } public static int navigationBars() { return 2; }
        } }""",
    "android/view/WindowInsetsAnimationControlListener.java": """package android.view;
        public interface WindowInsetsAnimationControlListener {
            void onReady(WindowInsetsAnimationController c,int types);
            void onFinished(WindowInsetsAnimationController c);
            void onCancelled(WindowInsetsAnimationController c);
        }""",
    "android/view/WindowInsetsAnimationController.java": """package android.view;
        import android.graphics.Insets;
        public class WindowInsetsAnimationController {
            public final Insets hidden=new Insets(); public Insets current;
            public float alpha=1; public boolean ready=true, finished;
            public Insets getHiddenStateInsets() { return hidden; }
            public boolean isReady() { return ready; }
            public void setInsetsAndAlpha(Insets insets,float alpha,float fraction) { current=insets; this.alpha=alpha; }
            public void finish(boolean shown) { if(shown) throw new AssertionError("released as visible"); ready=false; finished=true; }
        }""",
    "android/view/WindowInsetsController.java": """package android.view;
        import android.os.CancellationSignal;
        public class WindowInsetsController {
            public static final int BEHAVIOR_DEFAULT=1;
            public interface OnControllableInsetsChangedListener { void onControllableInsetsChanged(WindowInsetsController c,int types); }
            public int behavior=2, requests, hiddenTypes; public boolean deliverReady=true;
            public WindowInsetsAnimationController surface;
            public WindowInsetsAnimationControlListener pending;
            public CancellationSignal cancellation;
            public OnControllableInsetsChangedListener changes;
            public int getSystemBarsBehavior() { return behavior; }
            public void setSystemBarsBehavior(int behavior) { this.behavior=behavior; }
            public void hide(int types) { hiddenTypes=types; }
            public void addOnControllableInsetsChangedListener(OnControllableInsetsChangedListener l) { changes=l; l.onControllableInsetsChanged(this,3); }
            public void removeOnControllableInsetsChangedListener(OnControllableInsetsChangedListener l) { if(changes==l) changes=null; }
            public void controlWindowInsetsAnimation(int types,long duration,Object interpolator,CancellationSignal signal,WindowInsetsAnimationControlListener l) {
                if(types!=3 || duration!=-1) throw new AssertionError("wrong bars or lifetime");
                requests++; cancellation=signal; pending=l; surface=new WindowInsetsAnimationController();
                if(deliverReady) l.onReady(surface,types);
            }
            public void revoke() { surface.ready=false; pending.onCancelled(surface); }
        }""",
}

REPLAY = r"""package dev.idroid.panel;
import android.os.Build;
import android.os.CancellationSignal;
import android.view.*;
public class GestureSystemBarsReplay {
    static void check(boolean ok,String message) { if(!ok) throw new AssertionError(message); }
    static void restored(Window w) {
        check(w.status==11 && w.navigation==22 && w.divider==33,"bar colors not restored");
        check(w.statusContrast && w.navigationContrast,"bar contrasts not restored");
        check(w.attrs.flags==83,"restoring bar flags changed another flag");
    }
    public static void main(String[] args) {
        Window w=new Window();
        GestureSystemBars bars=new GestureSystemBars(w);
        bars.setBlocked(true);
        check(w.status==0 && w.navigation==0 && w.divider==0,"bar backgrounds still visible");
        check(!w.statusContrast && !w.navigationContrast,"contrast protection still draws a scrim");
        check(w.insets.behavior==1 && w.insets.hiddenTypes==3,"transient behavior still enabled");
        check(w.insets.surface.current==w.insets.surface.hidden && w.insets.surface.alpha==0,"bar surfaces not hidden");
        bars.keepHidden(); bars.setBlocked(true);
        check(w.insets.requests==1,"repeated touches replaced a live controller");
        w.insets.revoke();
        check(w.decor.posted.size()==1,"revoked surfaces not requested again");
        w.decor.drain();
        check(w.insets.requests==2 && w.insets.surface.alpha==0,"revoked surfaces not hidden again");
        WindowInsetsAnimationController active=w.insets.surface;
        CancellationSignal cancellation=w.insets.cancellation;
        w.attrs.flags|=64;
        bars.setBlocked(false);
        restored(w);
        check(active.finished && cancellation.canceled,"surface control leaked on release");
        check(w.insets.behavior==2 && w.insets.changes==null && w.decor.posted.isEmpty(),"bar behavior or callbacks leaked");
        bars.keepHidden(); bars.setBlocked(false);
        check(w.insets.requests==2,"unblocked window requested surface control");

        w=new Window(); w.attrs.flags|=64; w.insets.deliverReady=false;
        bars=new GestureSystemBars(w); bars.setBlocked(true);
        WindowInsetsAnimationControlListener late=w.insets.pending;
        late.onCancelled(null);
        check(w.decor.posted.isEmpty(),"rejected request retries without a new event");
        bars.keepHidden();
        check(w.insets.requests==2,"next touch does not retry rejected request");
        bars.setBlocked(false);
        WindowInsetsAnimationController stale=new WindowInsetsAnimationController();
        late.onReady(stale,3);
        check(stale.finished,"late controller survives release");
        restored(w);

        Build.VERSION.SDK_INT=29;
        w=new Window(); w.attrs.flags|=64;
        bars=new GestureSystemBars(w); bars.setBlocked(true); bars.keepHidden();
        check(w.insets.requests==0 && !w.navigationContrast,"Android 10 fallback is not isolated");
        bars.setBlocked(false); restored(w);
        System.out.println("PASS: hidden surfaces, scrims, revocation, release, late callbacks and Android 10");
    }
}
"""


class GestureSystemBarsTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("javac") and shutil.which("java"), "requires JDK")
    def test_surface_lifetime(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            sources = []
            for name, text in {**STUBS, "dev/idroid/panel/GestureSystemBarsReplay.java": REPLAY}.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("// SPDX-License-Identifier: GPL-3.0-or-later\n" + text, encoding="utf-8")
                sources.append(str(path))
            sources.append(str(ROOT / "app/src/dev/idroid/panel/GestureSystemBars.java"))
            subprocess.run(["javac", "--release", "8", "-encoding", "UTF-8", "-d", str(root), *sources], check=True, timeout=30)
            subprocess.run(["java", "-cp", str(root), "dev.idroid.panel.GestureSystemBarsReplay"], check=True, timeout=10)

    def test_short_descriptions(self):
        for locale in ("values-zh", "values-b+zh+Hant"):
            texts = ET.parse(ROOT / "app/res" / locale / "android_gestures.xml").getroot()
            for entry in texts:
                if entry.attrib["name"] in ("android_gestures_detail", "android_gestures_shortcut_detail", "android_gestures_screenshot", "android_gestures_count_hint"):
                    with self.subTest(locale=locale, key=entry.attrib["name"]):
                        self.assertLessEqual(len(entry.text), 20)
                        self.assertNotIn("\n", entry.text)


if __name__ == "__main__":
    unittest.main()
