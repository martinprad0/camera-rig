#!/usr/bin/env python3.11
"""True instruction latency on the ZV-E10, measured with raw PTP over USB bulk.

Why this exists: libgphoto2 answers `get_single_config` from its own property
cache in ~12 microseconds, which is far below a USB 2.0 round trip and is not a
measurement of the camera at all. To time an actual instruction we have to put
a PTP container on the wire ourselves.

Nothing else may hold the interface while this runs -- quit gphoto2 first.
Read-only: OpenSession, GetDeviceInfo, GetDevicePropValue, CloseSession.

    toolbox run -c python python3.11 tools/bench/raw_ptp.py -n 300
"""

import argparse
import json
import statistics
import struct
import time
from pathlib import Path

import usb.core
import usb.util

ROOT = Path(__file__).resolve().parents[2]
RESULTS = ROOT / "results"

VENDOR, PRODUCT = 0x054C, 0x0D97          # Sony ZV-E10

CONTAINER_CMD, CONTAINER_DATA, CONTAINER_RESP = 1, 2, 3
OP_GET_DEVICE_INFO = 0x1001
OP_OPEN_SESSION = 0x1002
OP_CLOSE_SESSION = 0x1003
OP_GET_DEVICE_PROP_VALUE = 0x1015
RESP_OK = 0x2001
RESP_SESSION_ALREADY_OPEN = 0x201E

WARMUP = 5


class Ptp:
    def __init__(self, dev, ep_out, ep_in):
        self.dev, self.ep_out, self.ep_in = dev, ep_out, ep_in
        self.tid = 0

    def _send(self, code, params=()):
        self.tid += 1
        body = b"".join(struct.pack("<I", p) for p in params)
        pkt = struct.pack("<IHHI", 12 + len(body), CONTAINER_CMD, code, self.tid) + body
        self.ep_out.write(pkt)

    def _read(self):
        """One container. Bulk reads come back in 512-byte packets."""
        buf = bytes(self.ep_in.read(self.ep_in.wMaxPacketSize, timeout=5000))
        if len(buf) < 12:
            raise IOError(f"short container: {len(buf)} bytes")
        length, ctype, code, _tid = struct.unpack("<IHHI", buf[:12])
        while len(buf) < length:
            buf += bytes(self.ep_in.read(
                min(self.ep_in.wMaxPacketSize, length - len(buf)), timeout=5000))
        return ctype, code, buf[12:length]

    def clear_stall(self):
        """A stalled bulk endpoint stays stalled until explicitly cleared."""
        for ep in (self.ep_in, self.ep_out):
            try:
                self.dev.clear_halt(ep.bEndpointAddress)
            except usb.core.USBError:
                pass

    def transact(self, code, params=()):
        """Command, optional data phase, response. Returns (resp_code, payload)."""
        self._send(code, params)
        ctype, rcode, payload = self._read()
        data = b""
        if ctype == CONTAINER_DATA:
            data = payload
            ctype, rcode, _ = self._read()
        return rcode, data

    def probe(self, code, params=()):
        """Try an op; on a stall, clear it and report failure instead of dying.

        Sony's vendor properties (0xd2xx) stall a plain GetDevicePropValue --
        they need the SDIOConnect handshake (0x9201/0x9202/0x9205) first, which
        libgphoto2's ptp2 driver performs and we deliberately do not. Standard
        PTP properties (0x5xxx) answer without it.
        """
        try:
            rc, data = self.transact(code, params)
            return (rc == RESP_OK), rc, data
        except usb.core.USBError:
            self.clear_stall()
            self.tid += 1          # the stalled transaction id is spent
            return False, None, b""


def open_camera():
    dev = usb.core.find(idVendor=VENDOR, idProduct=PRODUCT)
    if dev is None:
        raise SystemExit("ZV-E10 not found on USB. Camera on? PC Remote mode?")
    cfg = dev.get_active_configuration()
    intf = next(i for i in cfg if i.bInterfaceClass == 6)   # Imaging / PTP
    try:
        usb.util.claim_interface(dev, intf.bInterfaceNumber)
    except usb.core.USBError as e:
        raise SystemExit(f"cannot claim the PTP interface ({e}). Something else "
                         "holds it -- quit gphoto2 and any GVFS camera mount.")
    ep_out = usb.util.find_descriptor(
        intf, custom_match=lambda e: usb.util.endpoint_direction(e.bEndpointAddress)
        == usb.util.ENDPOINT_OUT and usb.util.endpoint_type(e.bmAttributes)
        == usb.util.ENDPOINT_TYPE_BULK)
    ep_in = usb.util.find_descriptor(
        intf, custom_match=lambda e: usb.util.endpoint_direction(e.bEndpointAddress)
        == usb.util.ENDPOINT_IN and usb.util.endpoint_type(e.bmAttributes)
        == usb.util.ENDPOINT_TYPE_BULK)
    ptp = Ptp(dev, ep_out, ep_in)
    # A previous run that stalled leaves the endpoint halted, and every
    # subsequent write fails with a pipe error until it is cleared. Always
    # start from a known state.
    ptp.clear_stall()
    return dev, intf, ptp


def summarise(xs):
    s = sorted(xs)
    q = lambda p: s[min(len(s) - 1, int(round(p * (len(s) - 1))))]
    return {"n": len(s), "min_ms": round(s[0], 3),
            "median_ms": round(statistics.median(s), 3),
            "p95_ms": round(q(0.95), 3), "max_ms": round(s[-1], 3),
            "stdev_ms": round(statistics.stdev(s), 3) if len(s) > 1 else 0.0}


def bench(ptp, code, params, n, out, label):
    lat = []
    for i in range(n + WARMUP):
        t0 = time.perf_counter()
        rc, _ = ptp.transact(code, params)
        dt = (time.perf_counter() - t0) * 1000
        if rc != RESP_OK:
            raise SystemExit(f"{label}: PTP response 0x{rc:04x}")
        if i >= WARMUP:
            lat.append(dt)
            out.write(json.dumps({"op": label, "i": i - WARMUP,
                                  "ms": round(dt, 3)}) + "\n")
    s = summarise(lat)
    s.update({"record": "summary", "op": label})
    return s


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-n", type=int, default=300)
    ap.add_argument("--prop", type=lambda s: int(s, 16), default=None,
                    help="property code in hex; default: autodetect a standard one")
    args = ap.parse_args()

    RESULTS.mkdir(exist_ok=True)
    path = RESULTS / f"rawptp-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"

    dev, intf, ptp = open_camera()
    summaries = []
    try:
        ok, rc, _ = ptp.probe(OP_OPEN_SESSION, (1,))
        if not ok and rc == RESP_SESSION_ALREADY_OPEN:
            ok = True                      # fine -- reuse the open session
        if not ok and rc is None:
            # Still stalled after clearing: the interface needs re-enumerating.
            print("endpoint stalled; resetting the USB device and retrying")
            dev.reset()
            time.sleep(2)
            usb.util.dispose_resources(dev)
            dev, intf, ptp = open_camera()
            ok, rc, _ = ptp.probe(OP_OPEN_SESSION, (1,))
        if not ok:
            raise SystemExit(f"OpenSession failed: "
                             f"{'stall' if rc is None else f'0x{rc:04x}'}")
        # Find a property that answers without the Sony handshake.
        candidates = [args.prop] if args.prop else [0x5005, 0x500A, 0x500B, 0x500E, 0x5013]
        prop = next((c for c in candidates if ptp.probe(OP_GET_DEVICE_PROP_VALUE, (c,))[0]),
                    None)

        with path.open("w") as out:
            out.write(json.dumps({
                "record": "header", "transport": "A (USB, PC Remote), raw PTP",
                "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "n": args.n,
                "prop": f"0x{prop:04x}" if prop else None,
                "warmup_discarded": WARMUP,
                "note": "measured on the wire, bypassing libgphoto2's cache",
                "vendor_props_stall": "0xd2xx needs SDIOConnect; not performed here",
            }) + "\n")
            # The cheapest standard round trip -> the floor of the control channel.
            summaries.append(bench(ptp, OP_GET_DEVICE_INFO, (), args.n,
                                   out, "GetDeviceInfo"))
            if prop:
                summaries.append(bench(ptp, OP_GET_DEVICE_PROP_VALUE, (prop,),
                                       args.n, out,
                                       f"GetDevicePropValue(0x{prop:04x})"))
            else:
                print("no standard property answered; only GetDeviceInfo timed")
            for s in summaries:
                out.write(json.dumps(s) + "\n")
        ptp.transact(OP_CLOSE_SESSION)
    finally:
        usb.util.release_interface(dev, intf.bInterfaceNumber)
        usb.util.dispose_resources(dev)

    print(json.dumps(summaries, indent=2))
    print(f"\nraw samples: {path}")


if __name__ == "__main__":
    main()
