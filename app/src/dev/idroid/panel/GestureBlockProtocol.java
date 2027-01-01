// SPDX-License-Identifier: GPL-3.0-or-later

package dev.idroid.panel;

import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.io.IOException;

/** Private app/root-helper pipe. MotionEvent parcels never cross an Android version or device. */
final class GestureBlockProtocol {
    static final int READY = 0x69444731, APPLIED = 1, MOTION = 2;
    static final int HEARTBEAT = -1;
    static final int MAX_EVENT_BYTES = 65536;
    static final int LEASE_MS = 5000;

    static boolean capturesSource(int source) {
        // Android InputDevice.SOURCE_TOUCHSCREEN and SOURCE_STYLUS (public API constants).
        return (source & 0x1002) == 0x1002 || (source & 0x4002) == 0x4002;
    }

    static byte[] readEvent(DataInputStream in) throws IOException {
        int length = in.readInt();
        if (length <= 0 || length > MAX_EVENT_BYTES) throw new IOException("Invalid captured event length");
        byte[] bytes = new byte[length];
        in.readFully(bytes);
        return bytes;
    }

    static void writeEvent(DataOutputStream out, int session, byte[] bytes) throws IOException {
        if (bytes.length <= 0 || bytes.length > MAX_EVENT_BYTES) throw new IOException("Captured event too large");
        out.writeInt(MOTION);
        out.writeInt(session);
        out.writeInt(bytes.length);
        out.write(bytes);
    }

    private GestureBlockProtocol() { }
}
