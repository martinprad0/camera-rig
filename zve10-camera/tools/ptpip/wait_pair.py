#!/usr/bin/env python3
"""Wait for the camera to enter its pairing state, then complete the handshake.

Run this, then press Pairing on the body whenever you like. The two states are
told apart by how the camera answers Init_Command_Request:

  Init_Fail reason 1, immediately   not in pairing state -- retry shortly
  silence, socket held open        the approval dialog is ON SCREEN -- wait it
                                   out, because disconnecting cancels the dialog

That second case is why a fixed short timeout cannot work: the first probe of
this body timed out after 4 s and threw away an approval that was already being
offered. Here, silence switches the client into a long patient wait.
"""

import argparse
import socket
import struct
import sys
import time
import uuid

sys.path.insert(0, __import__("os").path.dirname(__file__))
from client import (INIT_CMD_ACK, INIT_FAIL, PORT, TYPE_NAMES, connect_event,
                    identity, packet, read_packet)

SHORT = 3.0        # long enough to receive an immediate Init_Fail
PATIENT = 180.0    # once the camera goes quiet, a dialog is up: wait properly


def one_attempt(ip, guid, name):
    """Returns 'rejected', 'timeout', 'closed', or (sock, conn) on success."""
    sock = socket.socket()
    sock.settimeout(SHORT)
    try:
        sock.connect((ip, PORT))
    except OSError as e:
        sock.close()
        return f"unreachable: {e}"
    body = guid + name.encode("utf-16-le") + b"\x00\x00" + struct.pack("<I", 0x00010000)
    sock.sendall(packet(INIT_CMD_REQ := 1, body))
    try:
        ptype, reply = read_packet(sock)
    except socket.timeout:
        # The dialog is on screen. Hold the socket open and keep waiting.
        print("    camera went quiet -- approval dialog is on screen, holding "
              f"up to {PATIENT:.0f} s. Press the centre button to allow.", flush=True)
        sock.settimeout(PATIENT)
        try:
            ptype, reply = read_packet(sock)
        except socket.timeout:
            sock.close()
            return "timeout"
    if ptype is None:
        sock.close()
        return "closed"
    if ptype == INIT_FAIL:
        reason = struct.unpack("<I", reply[:4])[0] if len(reply) >= 4 else -1
        sock.close()
        return f"rejected (reason {reason})"
    if ptype != INIT_CMD_ACK:
        sock.close()
        return f"unexpected {ptype} ({TYPE_NAMES.get(ptype, '?')})"
    conn = struct.unpack("<I", reply[:4])[0]
    cam = reply[20:].decode("utf-16-le", "replace").strip("\x00")
    print(f"\n*** PAIRED. Init_Command_ACK connection 0x{conn:08x}, camera {cam!r}",
          flush=True)
    return sock, conn


def main():
    p = argparse.ArgumentParser()
    p.add_argument("ip")
    p.add_argument("--minutes", type=float, default=6.0)
    args = p.parse_args()

    guid, name, fresh = identity()
    print(f"initiator GUID {uuid.UUID(bytes=guid)}  name {name!r}"
          f"{' (new)' if fresh else ' (saved, reused)'}")
    print("Now on the camera: MENU -> Network -> PC Remote Function -> Pairing.")
    print("Waiting...", flush=True)

    deadline = time.time() + args.minutes * 60
    last = None
    while time.time() < deadline:
        result = one_attempt(args.ip, guid, name)
        if isinstance(result, tuple):
            sock, conn = result
            try:
                connect_event(args.ip, conn, 10.0)
            except Exception as e:
                print(f"  (event channel: {e})")
            sock.close()
            print("\nPairing is stored against this GUID. Reconnect any time with:")
            print(f"  tools/ptpip/client.py info {args.ip}")
            return 0
        if result != last:
            print(f"  [{time.strftime('%H:%M:%S')}] {result}", flush=True)
            last = result
        time.sleep(4)
    print("\ngave up waiting; the camera never entered its pairing state.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
