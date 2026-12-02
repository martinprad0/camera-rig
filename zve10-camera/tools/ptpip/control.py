#!/usr/bin/env python3
"""Sony's two write paths over PTP/IP, and latency measurement for both.

SDIOGetExtDeviceInfo (0x9202) returns TWO arrays, and the split matters:

  array 0, 65 codes   settable properties -> write with SDIOSetExtDevicePropValue
                      (0x9205): shutter speed, ISO, white balance, zoom scale.
  array 1, 16 codes   device CONTROLS -> write with SDIOControlDevice (0x9207):
                      shutter release (0xd2c1/0xd2c2), movie record (0xd2c8),
                      and 0xd2dd Zoom Operation.

libgphoto2 exposes 0xd2dd as an ordinary property, so writing it goes out as a
property set. The camera accepts that and does nothing, which is exactly the
"accepted then inert" behaviour seen over USB with the power-zoom lens. Driving
it as a control is the hypothesis this module exists to test.

0xd2dd is a MOMENTARY control, not a position: -1 zooms wide, +1 zooms tele,
0 stops. It must be returned to 0 or the lens keeps travelling, so every helper
here stops the motor in a finally block.
"""

import struct
import time

from props import TYPES, parse_all

OP_SDIO_SET_PROP = 0x9205
OP_SDIO_CONTROL = 0x9207
OP_SDIO_GET_ALL = 0x9209
RC_OK = 0x2001


def encode(value, dtype):
    """Encode a value in a property's declared PTP data type."""
    if dtype not in TYPES:
        raise ValueError(f"cannot encode data type 0x{dtype:04x}")
    fmt, _size = TYPES[dtype]
    return struct.pack(fmt, int(value))


def read_props(sock, operation, counter):
    data, code, _ = operation(sock, OP_SDIO_GET_ALL, params=(0xC8,),
                              txn=next(counter))
    return parse_all(data) if code == RC_OK else {}


def write(sock, operation, counter, code, value, dtype, control=False):
    """One write. Returns (response_code, accept_ms).

    `accept_ms` is the round trip for the camera to acknowledge the request. It
    is NOT the time for the setting to take effect -- over USB those two differ
    by about 100x, and they differ here too, so settle is measured separately.
    """
    opcode = OP_SDIO_CONTROL if control else OP_SDIO_SET_PROP
    payload = encode(value, dtype)
    t0 = time.perf_counter()
    _, rc, _ = operation(sock, opcode, params=(code,), txn=next(counter),
                         data=payload)
    return rc, (time.perf_counter() - t0) * 1000


def settle(sock, operation, counter, code, predicate, timeout=6.0):
    """Poll the property tree until `predicate(descriptor)` holds.

    Returns (settle_ms, final_value) or (None, last_value) on timeout.
    """
    t0 = time.perf_counter()
    last = None
    while (time.perf_counter() - t0) < timeout:
        props = read_props(sock, operation, counter)
        d = props.get(code)
        if d is not None:
            last = d["value"]
            if predicate(d):
                return (time.perf_counter() - t0) * 1000, last
    return None, last


def zoom_pulse(sock, operation, counter, direction, hold_s, watch=(0xd25d, 0xd25c)):
    """Drive 0xd2dd for `hold_s` seconds, then stop. Returns observations.

    Always stops the motor, including on error: a momentary control left at
    +/-1 keeps the lens travelling.
    """
    before = read_props(sock, operation, counter)
    obs = {"direction": direction, "hold_s": hold_s,
           "before": {f"0x{c:04x}": before[c]["value"] for c in watch if c in before}}
    try:
        rc, accept = write(sock, operation, counter, 0xd2dd, direction, 0x0001,
                           control=True)
        obs["rc"] = f"0x{rc:04x}"
        obs["accept_ms"] = accept
        if rc != RC_OK:
            return obs
        samples = []
        t0 = time.perf_counter()
        while (time.perf_counter() - t0) < hold_s:
            props = read_props(sock, operation, counter)
            samples.append({"t_ms": (time.perf_counter() - t0) * 1000,
                            **{f"0x{c:04x}": props[c]["value"]
                               for c in watch if c in props}})
        obs["samples"] = samples
    finally:
        stop_rc, stop_ms = write(sock, operation, counter, 0xd2dd, 0, 0x0001,
                                 control=True)
        obs["stop_rc"] = f"0x{stop_rc:04x}"
        obs["stop_ms"] = stop_ms
    after = read_props(sock, operation, counter)
    obs["after"] = {f"0x{c:04x}": after[c]["value"] for c in watch if c in after}
    obs["moved"] = obs["before"] != obs["after"]
    return obs
