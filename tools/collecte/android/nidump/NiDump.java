// "No-idle" UI dump: same XML as `uiautomator dump`, but without waitForIdle, so it works
// while videos autoplay (the player fires ~10 content-changed events/s and the stock
// command gives up with "could not get idle state").
//
// Uses the device's own /system/framework/uiautomator.jar classes via reflection, so it
// compiles against android.jar only. Build + run: see build.sh.
//
//   CLASSPATH=/data/local/tmp/nidump.dex:/system/framework/uiautomator.jar \
//     app_process /system/bin NiDump /data/local/tmp/nidump.xml [settleMs [width height]]
//     app_process /system/bin NiDump --settext <base64 utf-8 text>   # Unicode typing

import android.app.UiAutomation;
import android.view.accessibility.AccessibilityNodeInfo;
import java.io.File;
import java.lang.reflect.Method;

public class NiDump {
    public static void main(String[] args) throws Exception {
        if (args.length > 0 && args[0].equals("--settext")) {
            setText(args.length > 1 ? args[1] : "");
            return;
        }
        String out = args.length > 0 ? args[0] : "/data/local/tmp/nidump.xml";
        long settle = args.length > 1 ? Long.parseLong(args[1]) : 300;

        Class<?> wrapperCls = Class.forName("com.android.uiautomator.core.UiAutomationShellWrapper");
        Object wrapper = wrapperCls.getConstructor().newInstance();
        wrapperCls.getMethod("connect").invoke(wrapper);
        try {
            try {
                wrapperCls.getMethod("setCompressedLayoutHeirarchy", boolean.class).invoke(wrapper, false);
            } catch (NoSuchMethodException e) {
                // older/newer spelling; default is uncompressed anyway
            }
            UiAutomation ua = (UiAutomation) wrapperCls.getMethod("getUiAutomation").invoke(wrapper);
            // Short best-effort settle instead of a hard idle requirement.
            try {
                ua.waitForIdle(settle, settle * 3);
            } catch (Exception ignored) {
            }
            AccessibilityNodeInfo root = null;
            for (int i = 0; i < 10 && root == null; i++) {
                root = ua.getRootInActiveWindow();
                if (root == null) Thread.sleep(200);
            }
            if (root == null) {
                System.err.println("ERROR: null root node");
                System.exit(2);
            }
            Class<?> dumper = Class.forName("com.android.uiautomator.core.AccessibilityNodeInfoDumper");
            Method m = dumper.getMethod("dumpWindowToFile", AccessibilityNodeInfo.class, File.class,
                    int.class, int.class, int.class);
            // Bounds are clipped to (width, height): passing 0 collapses every node to [0,0][0,0].
            int[] size = displaySize(args);
            m.invoke(null, root, new File(out), size[2], size[0], size[1]);
            System.out.println("dumped " + out);
        } finally {
            wrapperCls.getMethod("disconnect").invoke(wrapper);
        }
    }

    /**
     * Put Unicode text into the focused input field (`adb shell input text` is ASCII-only).
     * The text arrives base64-encoded (UTF-8) so the shell never has to quote it.
     */
    private static void setText(String b64) throws Exception {
        String text = new String(java.util.Base64.getDecoder().decode(b64), "UTF-8");
        Class<?> wrapperCls = Class.forName("com.android.uiautomator.core.UiAutomationShellWrapper");
        Object wrapper = wrapperCls.getConstructor().newInstance();
        wrapperCls.getMethod("connect").invoke(wrapper);
        try {
            UiAutomation ua = (UiAutomation) wrapperCls.getMethod("getUiAutomation").invoke(wrapper);
            AccessibilityNodeInfo target = null;
            for (int i = 0; i < 10 && target == null; i++) {
                AccessibilityNodeInfo root = ua.getRootInActiveWindow();
                if (root != null) {
                    target = root.findFocus(AccessibilityNodeInfo.FOCUS_INPUT);
                    if (target == null || !target.isEditable()) target = firstEditable(root);
                }
                if (target == null) Thread.sleep(200);
            }
            if (target == null) {
                System.err.println("ERROR: no editable field on screen");
                System.exit(3);
            }
            android.os.Bundle b = new android.os.Bundle();
            b.putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, text);
            boolean ok = target.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, b);
            System.out.println(ok ? "settext ok" : "settext failed");
            if (!ok) System.exit(4);
        } finally {
            wrapperCls.getMethod("disconnect").invoke(wrapper);
        }
    }

    private static AccessibilityNodeInfo firstEditable(AccessibilityNodeInfo node) {
        if (node == null) return null;
        if (node.isEditable()) return node;
        for (int i = 0; i < node.getChildCount(); i++) {
            AccessibilityNodeInfo hit = firstEditable(node.getChild(i));
            if (hit != null) return hit;
        }
        return null;
    }

    /** {width, height, rotation}: args[2..3] if given, else the default display's real size. */
    private static int[] displaySize(String[] args) {
        if (args.length > 3) {
            return new int[] {Integer.parseInt(args[2]), Integer.parseInt(args[3]), 0};
        }
        try {
            Class<?> dmg = Class.forName("android.hardware.display.DisplayManagerGlobal");
            Object inst = dmg.getMethod("getInstance").invoke(null);
            Object info = dmg.getMethod("getDisplayInfo", int.class).invoke(inst, 0);
            Class<?> ic = info.getClass();
            int w = ic.getField("logicalWidth").getInt(info);
            int h = ic.getField("logicalHeight").getInt(info);
            int r = ic.getField("rotation").getInt(info);
            return new int[] {w, h, r};
        } catch (Exception e) {
            System.err.println("display size lookup failed (" + e + "); pass width height as args");
            return new int[] {10000, 10000, 0};
        }
    }
}
