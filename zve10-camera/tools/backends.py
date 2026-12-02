#!/usr/bin/env python3
"""One Sony PTP interface, two transports, identical capabilities on both.

PTP is the same protocol over the cable and over Wi-Fi; only the framing
differs. So both transports share every opcode, every property code and every
semantic below, and the only thing a subclass supplies is how to move bytes.

That matters because the obvious USB route -- libgphoto2 -- cannot express two
of this body's controls at all:

    0xd2dd  Zoom Operation   momentary motor: -1 wide, 0 stop, +1 tele
    0x5007  Aperture         relative step: 1 stops down, -1 opens up

Neither is a property. libgphoto2 models every Sony vendor code as one and
writes it with SetDevicePropValue, which this body accepts and ignores, so
through that library zoom is inert on USB and aperture is inert on Wi-Fi. Sent
as SDIOControlDevice (0x9207) both work on both transports. Driving the USB
bulk endpoints directly with pyusb therefore gains zoom on the cable -- it was
never a USB limitation, only a library one. Measured over USB: zoom position
0 -> 16 -> 51 -> 16 -> 0.

Only one thing may hold the USB interface at a time, so nothing here uses
libgphoto2; a gphoto2 session must be closed before this connects.
"""

import os
import struct
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "ptpip"))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "usbptp"))

PARAMS = ("ISO", "Shutter", "Aperture")

CODES = {"ISO": 0xd226, "Shutter": 0xd229, "Aperture": 0x5007}
RELATIVE = {"Aperture"}           # moves in steps, never jumps to a value
DTYPE = {"ISO": 0x0006, "Shutter": 0x0006, "Aperture": 0x0004}
FMT = {0x0001: "<b", 0x0002: "<B", 0x0003: "<h", 0x0004: "<H", 0x0006: "<I"}

# More settings, all absolute enums written with SDIOSetExtDevicePropValue like ISO. Codes and choice lists as this
# body reports them over Wi-Fi Direct (2026-09-30); the names are libgphoto2's for the same values over USB
# (results/inventory-20260920-215301.json), matched by position, plus Sony's SDK names for Creative Style and the
# zoom-setting table in docs/04. Choice lists come from the camera at run time, so a gated or missing choice is
# never offered. `SETTINGS` is PARAMS plus these, in menu order.
EXTRA = {
    "EV": (0xd200, None),                    # exposure compensation, 1/1000 EV; ro in M
    "White balance": (0x5005, {
        2: "Auto", 4: "Daylight", 0x8011: "Shade", 0x8010: "Cloudy", 6: "Tungsten",
        0x8001: "Fluor. warm", 0x8002: "Fluor. cool", 0x8003: "Fluor. day white",
        0x8004: "Fluor. daylight", 7: "Flash", 0x8030: "Underwater", 0x8012: "Color temp.",
        0x8020: "Custom 1", 0x8021: "Custom 2", 0x8022: "Custom 3"}),
    "Creative style": (0xd240, {1: "Standard", 2: "Vivid", 3: "Portrait", 4: "Landscape", 5: "Sunset",
                                6: "B/W", 13: "Sepia"}),
    "Picture profile": (0xd23f, {0: "Off", **{i: f"PP{i}" for i in range(1, 11)}}),
    "DRO": (0xd201, {1: "Off", 31: "DRO Auto", 17: "DRO Lv1", 18: "DRO Lv2", 19: "DRO Lv3", 20: "DRO Lv4",
                     21: "DRO Lv5", 32: "HDR Auto", 33: "HDR 1 EV", 34: "HDR 2 EV", 35: "HDR 3 EV",
                     36: "HDR 4 EV", 37: "HDR 5 EV", 38: "HDR 6 EV"}),
    "Focus": (0x500a, {2: "AF-S", 0x8005: "AF-A", 0x8004: "AF-C", 0x8006: "DMF", 1: "MF"}),
    "Metering": (0x500b, {0x8001: "Multi", 0x8002: "Center", 0x8004: "Spot", 0x8005: "Spot large",
                          0x8003: "Entire screen", 0x8006: "Highlight"}),
    "Drive": (0x5013, {
        1: "Single", 0x8012: "Cont. Lo", 0x8015: "Cont. Mid", 2: "Cont. Hi", 0x8010: "Cont. Hi+",
        0x8004: "Timer 10 s", 0x8003: "Timer 5 s", 0x8005: "Timer 2 s",
        0x8008: "Timer 10 s x3", 0x8009: "Timer 10 s x5", 0x800c: "Timer 5 s x3", 0x800d: "Timer 5 s x5",
        0x800e: "Timer 2 s x3", 0x800f: "Timer 2 s x5",
        0x8337: "Cont. BRK 0.3 EV x3", 0x8537: "Cont. BRK 0.3 EV x5", 0x8357: "Cont. BRK 0.5 EV x3",
        0x8557: "Cont. BRK 0.5 EV x5", 0x8377: "Cont. BRK 0.7 EV x3", 0x8577: "Cont. BRK 0.7 EV x5",
        0x8311: "Cont. BRK 1 EV x3", 0x8321: "Cont. BRK 2 EV x3", 0x8331: "Cont. BRK 3 EV x3",
        0x8336: "Single BRK 0.3 EV x3", 0x8536: "Single BRK 0.3 EV x5", 0x8356: "Single BRK 0.5 EV x3",
        0x8556: "Single BRK 0.5 EV x5", 0x8376: "Single BRK 0.7 EV x3", 0x8576: "Single BRK 0.7 EV x5",
        0x8310: "Single BRK 1 EV x3", 0x8320: "Single BRK 2 EV x3", 0x8330: "Single BRK 3 EV x3",
        0x8028: "WB BRK Hi", 0x8018: "WB BRK Lo", 0x8029: "DRO BRK Hi", 0x8019: "DRO BRK Lo"}),
    "Shoot mode": (0x500e, None),            # named by fmt_mode
    # Movie: file format picks the resolution, and "recording setting" is frame rate and bitrate in one code. Codes as
    # in Sony's Camera Remote SDK (CrRecordingSettingMovie); checked here: HD offers exactly the 7 NTSC codes below
    # and 4K the 4, matching the body's menu. The format change takes 2-2.6 s to show; the quality follows by itself.
    "Resolution": (0xd241, {8: "4K", 9: "HD"}),
    "Movie quality": (0xd242, {
        1: "60p 50M", 2: "30p 50M", 3: "24p 50M", 4: "50p 50M", 5: "25p 50M",
        0x18: "60p 25M", 0x19: "50p 25M", 0x1a: "30p 16M", 0x1b: "25p 16M",
        0x1c: "120p 100M", 0x1d: "100p 100M", 0x1e: "120p 60M", 0x1f: "100p 60M",
        0x20: "30p 100M", 0x21: "25p 100M", 0x22: "24p 100M", 0x23: "30p 60M",
        0x24: "25p 60M", 0x25: "24p 60M"}),
    "Aspect": (0xd211, {1: "3:2", 3: "4:3", 2: "16:9", 4: "1:1"}),
    "Image size": (0xd203, {1: "L", 2: "M", 3: "S"}),
    "Zoom mode": (0xd25f, {1: "Optical only", 2: "Smart zoom", 3: "Clear Image", 4: "Digital"}),
}
SETTINGS = PARAMS + tuple(EXTRA)
SORTED = {"ISO", "Shutter", "EV"}         # offered in numeric order; the others in the camera's own order

ZOOM, MOVIE, RECSTATE, ZOOMBAR = 0xd2dd, 0xd2c8, 0xd21d, 0xd25d
BATTERY = 0xd218                  # Battery Level, ro: 0..100 %, anything else = unknown (docs/04)
STEP_UP, STEP_DOWN = 1, 0xFFFF
STEP_GAP = 0.9                    # the body wants a gap, not an acknowledgement

# Shoot mode: 0x500e Exposure Program Mode. Stills are P/A/S/M = 2/3/4/1 plus
# the scene programs; Movie (P/A/S/M/Scene) is 0x8050-0x8054 and S&Q Motion is
# 0x8059-0x805c (docs/02-findings.md, Session 10 measured Movie M = 0x8053).
SHOOTMODE = 0x500e
# Programs where the aperture is the user's to set (A and M, stills / Movie / S&Q). Everywhere else the camera picks
# it, and a step is silently ignored -- which used to read as "at limit". Aperture reports getset = 0 in every mode
# (it is a relative control), so the mode is the only way to know.
APERTURE_MODES = {3, 1, 0x8051, 0x8053, 0x805a, 0x805c}
HALF_PRESS, FULL_PRESS = 0xd2c1, 0xd2c2   # controls: 2 = press, 1 = release
OP_GET_OBJECT = 0x1009
LIVEVIEW_HANDLE = 0xFFFFC002


def shutter_seconds(v):
    num, den = v >> 16, v & 0xFFFF
    return (num / den) if den else 0.0


def is_movie_mode(mode):
    """True for Movie and S&Q programs, False for stills, None if unknown."""
    if mode is None:
        return None
    return 0x8050 <= mode <= 0x805F


class SonyPtp:
    """Everything the controller needs, in terms of three transport hooks."""

    has_zoom = True

    # -- supplied by the subclass ----------------------------------------
    def _props(self):
        raise NotImplementedError

    def _set(self, code, value, dtype):
        raise NotImplementedError

    def _control(self, code, value, dtype):
        raise NotImplementedError

    def _get_object(self, handle):
        """(response_code, data) of one GetObject."""
        raise NotImplementedError

    # -- shared -----------------------------------------------------------
    def read(self):
        props = self._props()
        out = {}
        for param, code in CODES.items():
            d = props.get(code)
            relative = param in RELATIVE
            out[param] = d["value"] if d else None
            out[param + "_relative"] = relative
            # A relative control reports getset = 0 and is still settable, so
            # the writable flag alone would wrongly lock aperture out.
            out[param + "_rw"] = bool(d and (relative or
                                             (d["writable"] and d["enabled"])))
            out[param + "_options"] = (d.get("choices", []) if d else [])
        dtypes = self.__dict__.setdefault("_dtypes", {})
        for param, (code, _) in EXTRA.items():
            d = props.get(code)
            out[param] = d["value"] if d else None
            out[param + "_relative"] = False
            out[param + "_rw"] = bool(d and d["writable"] and d["enabled"])
            opts = list(d.get("choices") or []) if d else []
            if d and not opts and d.get("step") and \
                    (d["max"] - d["min"]) / d["step"] <= 200:   # a range
                opts = list(range(d["min"], d["max"] + 1, d["step"]))
            out[param + "_options"] = opts
            if d:
                dtypes[param] = d["type"]
        out["rec"] = props.get(RECSTATE, {}).get("value")
        bar = props.get(ZOOMBAR, {}).get("value")
        out["zoom"] = (bar & 0xFF) if bar is not None else None
        out["mode"] = props.get(SHOOTMODE, {}).get("value")
        if out["mode"] is not None and out["mode"] not in APERTURE_MODES:
            out["Aperture_rw"] = False
        out["movie"] = is_movie_mode(out["mode"])
        bat = props.get(BATTERY, {}).get("value")
        out["battery"] = bat if isinstance(bat, int) and 0 <= bat <= 100 else None
        return out

    def shoot_still(self):
        """Half press, full press, release both -- libgphoto2's Sony trigger
        sequence, sent as SDIOControlDevice. The same codes written as
        properties are inert (docs/04), so this path is the one to verify.
        The release is in a finally: a held full press keeps shooting."""
        try:
            self._control(HALF_PRESS, 2, 0x0004)
            time.sleep(0.25)              # time to focus
            self._control(FULL_PRESS, 2, 0x0004)
            time.sleep(0.15)
        finally:
            self._control(FULL_PRESS, 1, 0x0004)
            self._control(HALF_PRESS, 1, 0x0004)
        return True

    def liveview(self):
        """One liveview JPEG (1024x680 on this body), or None."""
        rc, blob = self._get_object(LIVEVIEW_HANDLE)
        if rc != 0x2001 or not blob:
            return None
        # Sony's liveview dataset starts with (offset u32, size u32) of the JPEG.
        if len(blob) >= 8:
            off, size = struct.unpack_from("<II", blob, 0)
            if 8 <= off < len(blob) and off + size <= len(blob) \
                    and blob[off:off + 2] == b"\xff\xd8":
                return bytes(blob[off:off + size])
        j = blob.find(b"\xff\xd8")
        return bytes(blob[j:]) if j >= 0 else None

    def fmt_mode(self, mode):
        if mode is None:
            return "?"
        names = {1: "M", 2: "P", 3: "A", 4: "S", 0x8050: "Movie P",
                 0x8051: "Movie A", 0x8052: "Movie S", 0x8053: "Movie M",
                 0x8054: "Movie Scene", 0x8059: "S&Q P", 0x805a: "S&Q A",
                 0x805b: "S&Q S", 0x805c: "S&Q M", 0x8000: "Auto",
                 0x8001: "Auto+", 0x8041: "Panorama", 7: "Portrait",
                 0x8011: "Sports", 0x8015: "Macro", 0x8014: "Landscape",
                 0x8012: "Sunset", 0x8013: "Night", 0x8016: "Twilight",
                 0x8017: "Night portrait", 0x8018: "Anti blur"}
        return names.get(mode, f"0x{mode:04x}")

    def write_value(self, param, value):
        if param in EXTRA:
            return self._set(EXTRA[param][0], value, self._dtypes[param])   # the type the camera declared
        return self._set(CODES[param], value, DTYPE[param])

    def step_relative(self, param, direction):
        self._control(CODES[param], STEP_UP if direction > 0 else STEP_DOWN,
                      0x0004)
        time.sleep(STEP_GAP)
        return True

    def zoom(self, direction):
        self._control(ZOOM, direction, 0x0001)
        return True

    def toggle_record(self):
        # 0xd2c8 value 2 ("down") toggles recording: it starts when idle and stops when recording. Do NOT follow it
        # with 1 ("up"): after a start, an up is taken as a stop, so press + release gave a 2-3 s clip that ended by
        # itself (measured 2026-09-30, ZV-E10 over Wi-Fi: down alone held a recording 6 s until an up stopped it;
        # down, down stopped it; an up while idle does nothing; three down-only start/stop cycles in a row all
        # worked, start 0.5-0.9 s, stop 2.3-2.7 s; a recording also survives the PTP session closing).
        self._control(MOVIE, 2, 0x0004)
        return True

    def fmt(self, param, value):
        if value is None:
            return "?"
        if param == "Shutter":
            num, den = value >> 16, value & 0xFFFF
            return "?" if not den else (f"{num}/{den}" if num == 1
                                        else f'{num/den:g}"')
        if param == "Aperture":
            return f"f/{value / 100:g}"
        if param == "ISO":
            return "AUTO" if value == 0xFFFFFF else str(value)
        if param == "EV":
            return f"{value / 1000:+.1f}" if value else "\u00b10.0"
        if param == "Shoot mode":
            return self.fmt_mode(value)
        names = EXTRA.get(param, (0, None))[1]
        if names:
            return names.get(value, f"0x{value:x}")
        return str(value)

    def order(self, param, options):
        if param == "Shutter":
            return sorted(options, key=shutter_seconds)
        return sorted(options) if param in SORTED or param not in EXTRA \
            else list(options)


class UsbBackend(SonyPtp):
    """Raw PTP on the USB bulk endpoints, bypassing libgphoto2 entirely."""

    name = "USB raw PTP"

    def __init__(self):
        from usbptp import UsbPtp
        self.cam = UsbPtp()

    def open(self):
        where = self.cam.open()
        self.cam.handshake()
        return where

    def close(self):
        self.cam.close_session()
        self.cam.close()

    def _props(self):
        return self.cam.props()

    def _set(self, code, value, dtype):
        return self.cam.set_prop(code, value, FMT[dtype])

    def _control(self, code, value, dtype):
        return self.cam.control(code, value, FMT[dtype])

    def _get_object(self, handle):
        rc, data, _ = self.cam.operation(OP_GET_OBJECT, params=(handle,))
        return rc, data


class PtpIpBackend(SonyPtp):
    """PTP/IP over the camera's Wi-Fi."""

    name = "Wi-Fi PTP/IP"

    def __init__(self, ip):
        self.ip = ip
        self.sock = self.evt = None
        self._n = 0

    def __next__(self):
        self._n += 1
        return self._n

    def open(self):
        from client import (OP_OPEN_SESSION, connect_command, connect_event,
                            identity, operation, sony_handshake)
        from control import read_props, write
        self._ops = (operation, read_props, write)
        guid, name, _ = identity()
        self.sock, conn = connect_command(self.ip, guid, name, 25.0)
        self.evt = connect_event(self.ip, conn, 25.0)
        operation(self.sock, OP_OPEN_SESSION, params=(1,), txn=0)
        sony_handshake(self.sock, self)
        return f"ZV-E10 at {self.ip}"

    def close(self):
        from client import OP_CLOSE_SESSION
        try:
            self._ops[0](self.sock, OP_CLOSE_SESSION, txn=next(self))
        except Exception:
            pass
        for s in (self.evt, self.sock):
            try:
                s.close()
            except Exception:
                pass

    def _props(self):
        operation, read_props, _ = self._ops
        return read_props(self.sock, operation, self)

    def _set(self, code, value, dtype):
        operation, _, write = self._ops
        rc, _ = write(self.sock, operation, self, code, value, dtype)
        return rc

    def _control(self, code, value, dtype):
        operation, _, write = self._ops
        rc, _ = write(self.sock, operation, self, code, value, dtype,
                      control=True)
        return rc

    def _get_object(self, handle):
        data, rc, _ = self._ops[0](self.sock, OP_GET_OBJECT, params=(handle,),
                                   txn=next(self))
        return rc, data


def detect(prefer=None):
    """USB first: it does not depend on a menu screen staying open."""
    notes = []
    if prefer in (None, "usb"):
        try:
            import usb.core
            if usb.core.find(idVendor=0x054C, idProduct=0x0D97) is not None:
                return UsbBackend(), "USB", notes
            notes.append("USB: no ZV-E10 in PC Remote mode (054c:0d97)")
        except ImportError:
            notes.append("USB: pyusb not importable")
        except Exception as e:
            notes.append(f"USB: {e}")

    if prefer in (None, "wifi"):
        import socket
        import subprocess
        candidates = []
        for line in subprocess.run(["ip", "route"], capture_output=True,
                                   text=True).stdout.splitlines():
            if line.startswith("default via"):
                candidates.append(line.split()[2])
        candidates.append("192.168.122.1")
        for ip in dict.fromkeys(candidates):
            s = socket.socket(); s.settimeout(1.0)
            try:
                s.connect((ip, 15740))
                return PtpIpBackend(ip), f"Wi-Fi ({ip})", notes
            except OSError:
                continue
            finally:
                s.close()
        notes.append("Wi-Fi: nothing listening on 15740")
    return None, None, notes
