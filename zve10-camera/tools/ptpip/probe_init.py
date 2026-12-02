#!/usr/bin/env python3
"""Probe the PTP/IP Init_Command_Request handshake on a Sony body.

libgphoto2's generic ptpip driver gets a silent timeout from the ZV-E10, so this
walks the init packet's variable parts one at a time and prints whatever comes
back, byte for byte. Read-only: it never sends an operation, only the handshake.

PTP/IP Init_Command_Request (ISO 15740 / PIMA 15740 over IP):
    uint32  length, including these 4 bytes
    uint32  packet type = 1
    byte16  initiator GUID
    utf16le initiator friendly name, NUL terminated
    uint32  protocol version            <- some implementations omit this

The reply should be Init_Command_ACK (type 2) carrying the session id the event
channel then has to quote.
"""

import argparse
import binascii
import socket
import struct
import sys
import time
import uuid

PORT = 15740
TYPE_INIT_CMD_REQ = 1
TYPE_INIT_CMD_ACK = 2
TYPE_INIT_FAIL = 5

TYPE_NAMES = {
    1: "Init_Command_Request", 2: "Init_Command_ACK",
    3: "Init_Event_Request", 4: "Init_Event_ACK",
    5: "Init_Fail", 6: "Operation_Request", 7: "Operation_Response",
    8: "Event", 9: "Start_Data", 10: "Data", 11: "Cancel", 12: "End_Data",
    13: "Ping", 14: "Pong",
}


def init_packet(guid: bytes, name: str, version=0x00010000):
    """Build Init_Command_Request. version=None omits the trailing field."""
    body = guid + name.encode("utf-16-le") + b"\x00\x00"
    if version is not None:
        body += struct.pack("<I", version)
    return struct.pack("<II", 8 + len(body), TYPE_INIT_CMD_REQ) + body


def show(label, blob):
    print(f"    {label} ({len(blob)} bytes)")
    for off in range(0, min(len(blob), 96), 16):
        chunk = blob[off:off + 16]
        hexs = binascii.hexlify(chunk, " ").decode()
        text = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        print(f"      {off:04x}  {hexs:<47}  {text}")


def attempt(ip, guid, name, version, timeout):
    """One handshake attempt. Returns the reply bytes, or None on timeout."""
    s = socket.socket()
    s.settimeout(timeout)
    try:
        t0 = time.perf_counter()
        s.connect((ip, PORT))
        connect_ms = (time.perf_counter() - t0) * 1000
        pkt = init_packet(guid, name, version)
        s.sendall(pkt)
        print(f"    connected in {connect_ms:.1f} ms, sent {len(pkt)} bytes")
        t0 = time.perf_counter()
        try:
            head = s.recv(8)
        except socket.timeout:
            print(f"    NO REPLY after {timeout:.1f} s (socket still open)")
            return None
        reply_ms = (time.perf_counter() - t0) * 1000
        if not head:
            print(f"    camera CLOSED the connection after {reply_ms:.1f} ms")
            return b""
        length, ptype = struct.unpack("<II", head[:8])
        rest = b""
        while len(rest) < length - 8:
            part = s.recv(length - 8 - len(rest))
            if not part:
                break
            rest += part
        print(f"    REPLY in {reply_ms:.1f} ms: type {ptype} "
              f"({TYPE_NAMES.get(ptype, 'unknown')}), length {length}")
        show("payload", rest)
        return head + rest
    finally:
        s.close()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("ip")
    p.add_argument("--timeout", type=float, default=5.0)
    p.add_argument("--name", default="Imaging Edge Desktop")
    args = p.parse_args()

    # The GUID matters to Sony: the body stores it when pairing, so a stable one
    # is what a real client would present.
    fixed = uuid.UUID("7a1e5b9c-0d4f-4c3a-9b21-5f6e8d0a1c34").bytes
    cases = [
        ("standard, version 0x00010000", fixed, args.name, 0x00010000),
        ("no trailing version field",    fixed, args.name, None),
        ("version 0x00000001",           fixed, args.name, 0x00000001),
        ("empty friendly name",          fixed, "",        0x00010000),
        ("random GUID",                  uuid.uuid4().bytes, args.name, 0x00010000),
    ]
    for label, guid, name, version in cases:
        print(f"\n[{label}]  name={name!r}")
        try:
            attempt(args.ip, guid, name, version, args.timeout)
        except OSError as e:
            print(f"    socket error: {e}")
        time.sleep(1.0)
    return 0


if __name__ == "__main__":
    sys.exit(main())
