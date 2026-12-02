#!/usr/bin/env python3
"""A minimal PTP/IP client for the Sony ZV-E10, for transport C.

libgphoto2 cannot be used here: its abilities list has only six PTP/IP entries
(Canon EOS, Fuji X, Nikon 1, Nikon DSLR, Ricoh Theta and a generic one) and no
Sony among them -- `Sony ZV-E10 (Control)` declares port bitmask 4, USB only.
The generic `PTP/IP Camera` driver reaches the socket but gets no reply.

Identity matters and is easy to get wrong. The camera stores the initiator GUID
when you approve a pairing on the body, and rejects every other GUID with
Init_Fail reason 1. So the GUID MUST be stable across runs: it is generated once
and kept in results/ptpip-identity.json. Never send a throwaway GUID -- you burn
the pairing approval on an identity you cannot reproduce.

Handshake, per ISO 15740 over IP:
  1. command connection  -> Init_Command_Request (1), expect Init_Command_ACK (2)
                            the ACK carries the connection number to quote next
  2. event connection    -> Init_Event_Request (3),   expect Init_Event_ACK (4)
Operations then travel on the command connection as Operation_Request (6).
"""

import argparse
import binascii
import json
import os
import socket
import struct
import sys
import time
import uuid

PORT = 15740
IDENTITY = os.path.join(os.path.dirname(__file__), "..", "..",
                        "results", "ptpip-identity.json")

INIT_CMD_REQ, INIT_CMD_ACK = 1, 2
INIT_EVT_REQ, INIT_EVT_ACK = 3, 4
INIT_FAIL = 5
OP_REQUEST, OP_RESPONSE = 6, 7
START_DATA, DATA, END_DATA = 9, 10, 12
EVENT = 8

TYPE_NAMES = {
    1: "Init_Command_Request", 2: "Init_Command_ACK", 3: "Init_Event_Request",
    4: "Init_Event_ACK", 5: "Init_Fail", 6: "Operation_Request",
    7: "Operation_Response", 8: "Event", 9: "Start_Data", 10: "Data",
    11: "Cancel", 12: "End_Data", 13: "Ping", 14: "Pong",
}

# Init_Fail reason codes, as the standard defines them.
FAIL_REASONS = {
    1: "rejected initiator -- this GUID is not paired with the body",
    2: "busy -- another client holds the connection",
    3: "unspecified",
}

OP_GET_DEVICE_INFO = 0x1001
OP_OPEN_SESSION = 0x1002
OP_CLOSE_SESSION = 0x1003

# Sony's vendor handshake, the same three opcodes transport A uses over USB.
OP_SDIO_CONNECT = 0x9201
OP_SDIO_GET_EXT_DEVICE_INFO = 0x9202
OP_SDIO_SET_EXT_PROP = 0x9205
OP_SDIO_CONTROL_DEVICE = 0x9207
OP_SDIO_GET_ALL_EXT_PROP_INFO = 0x9209

OP_GET_STORAGE_IDS = 0x1004
OP_GET_STORAGE_INFO = 0x1005
OP_GET_NUM_OBJECTS = 0x1006
OP_GET_OBJECT_HANDLES = 0x1007
OP_GET_OBJECT_INFO = 0x1008

RC_OK = 0x2001


def identity():
    """The stable initiator GUID and friendly name, created once and reused."""
    path = os.path.abspath(IDENTITY)
    try:
        with open(path) as fh:
            saved = json.load(fh)
        return uuid.UUID(saved["guid"]).bytes, saved["name"], False
    except (OSError, ValueError, KeyError):
        pass
    saved = {"guid": str(uuid.uuid4()), "name": "zve10-camera"}
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        json.dump(saved, fh, indent=2)
    return uuid.UUID(saved["guid"]).bytes, saved["name"], True


def packet(ptype, body=b""):
    return struct.pack("<II", 8 + len(body), ptype) + body


def recv_exact(sock, n):
    buf = b""
    while len(buf) < n:
        part = sock.recv(n - len(buf))
        if not part:
            return None
        buf += part
    return buf


def read_packet(sock):
    """One PTP/IP packet, or None if the peer closed."""
    head = recv_exact(sock, 8)
    if not head:
        return None, None
    length, ptype = struct.unpack("<II", head)
    body = recv_exact(sock, length - 8) if length > 8 else b""
    return ptype, (body or b"")


def hexdump(blob, limit=64):
    out = []
    for off in range(0, min(len(blob), limit), 16):
        chunk = blob[off:off + 16]
        text = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        out.append(f"      {off:04x}  {binascii.hexlify(chunk, ' ').decode():<47}  {text}")
    return "\n".join(out)


def connect_command(ip, guid, name, timeout):
    """Open the command connection. Returns (socket, connection_number)."""
    sock = socket.socket()
    sock.settimeout(timeout)
    sock.connect((ip, PORT))
    body = guid + name.encode("utf-16-le") + b"\x00\x00" + struct.pack("<I", 0x00010000)
    sock.sendall(packet(INIT_CMD_REQ, body))
    ptype, reply = read_packet(sock)
    if ptype is None:
        sock.close()
        raise ConnectionError("camera closed the command connection without replying")
    if ptype == INIT_FAIL:
        reason = struct.unpack("<I", reply[:4])[0] if len(reply) >= 4 else -1
        sock.close()
        raise ConnectionError(
            f"Init_Fail reason {reason}: {FAIL_REASONS.get(reason, 'unknown')}")
    if ptype != INIT_CMD_ACK:
        sock.close()
        raise ConnectionError(f"expected Init_Command_ACK, got {ptype} "
                              f"({TYPE_NAMES.get(ptype, '?')})")
    conn = struct.unpack("<I", reply[:4])[0]
    cam_name = reply[20:].split(b"\x00\x00")[0].decode("utf-16-le", "replace")
    print(f"  Init_Command_ACK  connection 0x{conn:08x}  camera {cam_name!r}")
    print(f"  camera GUID {binascii.hexlify(reply[4:20], ' ').decode()}")
    return sock, conn


def connect_event(ip, conn, timeout):
    """Open the event connection, quoting the connection number from the ACK."""
    sock = socket.socket()
    sock.settimeout(timeout)
    sock.connect((ip, PORT))
    sock.sendall(packet(INIT_EVT_REQ, struct.pack("<I", conn)))
    ptype, reply = read_packet(sock)
    if ptype != INIT_EVT_ACK:
        sock.close()
        raise ConnectionError(f"expected Init_Event_ACK, got {ptype} "
                              f"({TYPE_NAMES.get(ptype, '?')})")
    print("  Init_Event_ACK")
    return sock


def operation(sock, opcode, params=(), txn=0, data=None):
    """Send Operation_Request and collect any data phase plus the response code.

    Operation_Request layout -- note the opcode is uint16, not uint32. Packing it
    as 32 bits shifts the transaction id and every parameter by two bytes, and
    the camera answers by saying nothing at all rather than erroring.

        uint32  length
        uint32  packet type = 6
        uint32  data phase info   1 = none or data-in, 2 = data-out
        uint16  operation code
        uint32  transaction id
        uint32  parameters, up to five
    """
    phase = 2 if data is not None else 1
    body = struct.pack("<IHI", phase, opcode, txn)
    for p in params:
        body += struct.pack("<I", p)
    sock.sendall(packet(OP_REQUEST, body))

    if data is not None:
        sock.sendall(packet(START_DATA, struct.pack("<IQ", txn, len(data))))
        sock.sendall(packet(END_DATA, struct.pack("<I", txn) + data))

    payload_out, code, rparams = b"", None, []
    while True:
        ptype, payload = read_packet(sock)
        if ptype is None:
            break
        if ptype == START_DATA:
            continue          # header only: transaction id and total length
        if ptype in (DATA, END_DATA):
            payload_out += payload[4:]      # strip the transaction id
        elif ptype == OP_RESPONSE:
            code = struct.unpack("<H", payload[0:2])[0] if len(payload) >= 2 else None
            tail = payload[6:]
            rparams = [struct.unpack("<I", tail[i:i + 4])[0]
                       for i in range(0, len(tail) - 3, 4)]
            break
        elif ptype == EVENT:
            continue          # an async event can arrive mid-operation
    return payload_out, code, rparams


def ptp_string(blob, off):
    """PTP string: uint8 character count including the NUL, then UTF-16LE."""
    n = blob[off]
    off += 1
    if n == 0:
        return "", off
    raw = blob[off:off + n * 2]
    return raw.decode("utf-16-le", "replace").rstrip("\x00"), off + n * 2


def ptp_u16_array(blob, off):
    (count,) = struct.unpack("<I", blob[off:off + 4])
    off += 4
    vals = list(struct.unpack("<" + "H" * count, blob[off:off + count * 2]))
    return vals, off + count * 2


def parse_device_info(blob):
    """Decode the DeviceInfo dataset into a dict."""
    off = 0
    # uint16 standard version, uint32 vendor extension id, uint16 extension version
    std, vendor_id, vendor_ver = struct.unpack("<HIH", blob[0:8])
    off = 8
    vendor_desc, off = ptp_string(blob, off)
    (functional_mode,) = struct.unpack("<H", blob[off:off + 2]); off += 2
    ops, off = ptp_u16_array(blob, off)
    events, off = ptp_u16_array(blob, off)
    props, off = ptp_u16_array(blob, off)
    capture_fmt, off = ptp_u16_array(blob, off)
    image_fmt, off = ptp_u16_array(blob, off)
    manufacturer, off = ptp_string(blob, off)
    model, off = ptp_string(blob, off)
    device_version, off = ptp_string(blob, off)
    serial, off = ptp_string(blob, off)
    return {
        "standard_version": std, "vendor_extension_id": vendor_id,
        "vendor_extension_version": vendor_ver, "vendor_extension_desc": vendor_desc,
        "functional_mode": functional_mode,
        "operations": ops, "events": events, "properties": props,
        "capture_formats": capture_fmt, "image_formats": image_fmt,
        "manufacturer": manufacturer, "model": model,
        "device_version": device_version, "serial_number": serial,
    }


def cmd_pair(args):
    guid, name, fresh = identity()
    print(f"initiator GUID {uuid.UUID(bytes=guid)}  name {name!r}"
          f"{'  (newly created)' if fresh else '  (reused)'}")
    print(f"holding the connection for up to {args.timeout:.0f} s -- "
          f"approve on the camera when it asks")
    try:
        sock, conn = connect_command(args.ip, guid, name, args.timeout)
    except ConnectionError as e:
        print(f"FAILED: {e}")
        return 1
    print("\npaired and connected. This GUID is saved, so future runs reconnect "
          "without asking you again.")
    sock.close()
    return 0


def cmd_info(args):
    guid, name, _ = identity()
    sock, conn = connect_command(args.ip, guid, name, args.timeout)
    evt = connect_event(args.ip, conn, args.timeout)
    try:
        t0 = time.perf_counter()
        _, code, _ = operation(sock, OP_OPEN_SESSION, params=(1,), txn=0)
        print(f"  OpenSession    -> 0x{code:04x}  ({(time.perf_counter()-t0)*1000:.1f} ms)")
        t0 = time.perf_counter()
        data, code, _ = operation(sock, OP_GET_DEVICE_INFO, txn=1)
        print(f"  GetDeviceInfo  -> 0x{code:04x}  {len(data)} bytes  "
              f"({(time.perf_counter()-t0)*1000:.1f} ms)")
        if not data:
            print(hexdump(data, 96))
            return 1
        info = parse_device_info(data)
        print(f"\n  {info['manufacturer']} {info['model']}  "
              f"firmware {info['device_version']}  serial {info['serial_number']}")
        print(f"  PTP standard {info['standard_version'] / 100:.2f}, "
              f"vendor extension 0x{info['vendor_extension_id']:08x} "
              f"v{info['vendor_extension_version']} {info['vendor_extension_desc']!r}")
        for key in ("operations", "events", "properties"):
            vals = info[key]
            vendor = [v for v in vals if v >= 0x9000]
            print(f"\n  {key}: {len(vals)} total, {len(vendor)} vendor (>= 0x9000)")
            line = "    "
            for v in vals:
                if len(line) > 72:
                    print(line); line = "    "
                line += f"0x{v:04x} "
            if line.strip():
                print(line)
        os.makedirs("results", exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        out = f"results/ptpip-deviceinfo-{stamp}.json"
        with open(out, "w") as fh:
            json.dump(info, fh, indent=2)
        print(f"\n  written {out}")
        operation(sock, OP_CLOSE_SESSION, txn=2)
    finally:
        evt.close()
        sock.close()
    return 0



def sony_handshake(sock, counter):
    """Sony's mandatory vendor init, the same sequence libgphoto2 runs over USB.

    SDIOConnect is called with 1, then 2, then -- only after reading the extended
    device info -- with 3. Skipping any step leaves every vendor property
    invisible, because the property list itself is what 0x9202 returns.
    All four are data-in operations.
    """
    for phase in (1, 2):
        _, code, _ = operation(sock, OP_SDIO_CONNECT, params=(phase, 0, 0),
                               txn=next(counter))
        print(f"  SDIOConnect({phase})          -> 0x{code:04x}")
        if code != RC_OK:
            raise ConnectionError(f"SDIOConnect({phase}) failed 0x{code:04x}")

    data, code, _ = operation(sock, OP_SDIO_GET_EXT_DEVICE_INFO, params=(0xC8,),
                              txn=next(counter))
    print(f"  SDIOGetExtDeviceInfo    -> 0x{code:04x}, {len(data)} bytes")

    _, code, _ = operation(sock, OP_SDIO_CONNECT, params=(3, 0, 0), txn=next(counter))
    print(f"  SDIOConnect(3)          -> 0x{code:04x}")
    return data


def parse_ext_device_info(blob):
    """uint16 version, then three uint16 arrays: props, then two of controls."""
    if len(blob) < 2:
        return {}
    (version,) = struct.unpack("<H", blob[0:2])
    off = 2
    out = {"version": version, "arrays": []}
    while off + 4 <= len(blob):
        try:
            vals, off = ptp_u16_array(blob, off)
        except struct.error:
            break
        out["arrays"].append(vals)
    return out


def cmd_sony(args):
    """Full vendor handshake, then ask what storage and objects exist.

    The storage question is the one that matters: over USB PC Remote this body
    exposes no storage at all (get_storageinfo fails, zero objects at every
    depth), so liveview is the only image data that crosses the cable. The
    wireless operation list advertises GetStorageIDs, GetObjectHandles, GetObject
    and GetPartialObject, so it may not share that limit.
    """
    import itertools
    counter = itertools.count(1)
    guid, name, _ = identity()
    sock, conn = connect_command(args.ip, guid, name, args.timeout)
    evt = connect_event(args.ip, conn, args.timeout)
    try:
        _, code, _ = operation(sock, OP_OPEN_SESSION, params=(1,), txn=0)
        print(f"  OpenSession             -> 0x{code:04x}")
        ext = parse_ext_device_info(sony_handshake(sock, counter))
        print(f"\n  extension version 0x{ext.get('version', 0):04x}")
        for i, arr in enumerate(ext.get("arrays", [])):
            vendor = [v for v in arr if v >= 0xd000]
            print(f"  array {i}: {len(arr)} codes, {len(vendor)} in the 0xd2xx range")
            line = "    "
            for v in arr:
                if len(line) > 72:
                    print(line); line = "    "
                line += f"0x{v:04x} "
            if line.strip():
                print(line)

        print("\n  --- storage and objects ---")
        data, code, params = operation(sock, OP_GET_STORAGE_IDS, txn=next(counter))
        print(f"  GetStorageIDs           -> 0x{code:04x}, {len(data)} bytes")
        ids = []
        if code == RC_OK and len(data) >= 4:
            (count,) = struct.unpack("<I", data[0:4])
            ids = list(struct.unpack("<" + "I" * count, data[4:4 + count * 4]))
            print(f"    {count} storage id(s): " + ", ".join(f"0x{i:08x}" for i in ids))
        for sid in ids:
            data, code, _ = operation(sock, OP_GET_STORAGE_INFO, params=(sid,),
                                      txn=next(counter))
            print(f"  GetStorageInfo(0x{sid:08x}) -> 0x{code:04x}, {len(data)} bytes")
            if code == RC_OK and len(data) >= 26:
                stype, fstype, access, maxcap, freecap, freeimg = struct.unpack(
                    "<HHHQQI", data[0:26])
                label, _ = ptp_string(data, 26)
                print(f"    type 0x{stype:04x} fs 0x{fstype:04x} access 0x{access:04x}")
                print(f"    capacity {maxcap/1e9:.2f} GB, free {freecap/1e9:.2f} GB, "
                      f"{freeimg} images, label {label!r}")
            _, code, params = operation(sock, OP_GET_NUM_OBJECTS,
                                        params=(sid, 0, 0), txn=next(counter))
            n = params[0] if params else None
            print(f"  GetNumObjects           -> 0x{code:04x}, count {n}")
            data, code, _ = operation(sock, OP_GET_OBJECT_HANDLES,
                                      params=(sid, 0, 0), txn=next(counter))
            print(f"  GetObjectHandles        -> 0x{code:04x}, {len(data)} bytes")
            if code == RC_OK and len(data) >= 4:
                (count,) = struct.unpack("<I", data[0:4])
                handles = list(struct.unpack("<" + "I" * count, data[4:4 + count * 4]))
                print(f"    {count} object handle(s)" +
                      (": " + ", ".join(f"0x{h:08x}" for h in handles[:8]) if handles else ""))
        operation(sock, OP_CLOSE_SESSION, txn=next(counter))
    finally:
        evt.close()
        sock.close()
    return 0


def main():
    p = argparse.ArgumentParser(description=__doc__,
                               formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", choices=["pair", "info", "sony"])
    p.add_argument("ip")
    p.add_argument("--timeout", type=float, default=120.0)
    args = p.parse_args()
    return {"pair": cmd_pair, "info": cmd_info,
            "sony": cmd_sony}[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
