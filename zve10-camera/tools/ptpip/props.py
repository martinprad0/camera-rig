#!/usr/bin/env python3
"""Decode Sony's SDIOGetAllExtDevicePropInfo (0x9209) dataset.

Sony does not answer GetDeviceInfo with a property list -- it reports zero
properties -- so this dataset is the only way to see current values, ranges and
whether a property is writable right now. Each descriptor is:

    uint16  device property code
    uint16  data type
    uint8   get/set        0 = read only, 1 = read/write
    uint8   is enabled     Sony specific: 0 means gated by another setting
    <val>   factory default, in the declared data type
    <val>   current value,   in the declared data type
    uint8   form flag       0 none, 1 range, 2 enumeration
    range:  min, max, step  each in the declared data type
    enum:   uint16 count, then that many values

The is-enabled byte is the useful one. A property can be listed, declare
get/set = 1, and still refuse writes because the body has it gated -- which is
what "accepted then ignored" looked like over USB.
"""

import struct

# PTP data type codes -> (struct format, size in bytes)
TYPES = {
    0x0001: ("<b", 1), 0x0002: ("<B", 1),
    0x0003: ("<h", 2), 0x0004: ("<H", 2),
    0x0005: ("<i", 4), 0x0006: ("<I", 4),
    0x0007: ("<q", 8), 0x0008: ("<Q", 8),
}
TYPE_NAMES = {
    0x0001: "int8", 0x0002: "uint8", 0x0003: "int16", 0x0004: "uint16",
    0x0005: "int32", 0x0006: "uint32", 0x0007: "int64", 0x0008: "uint64",
    0x4002: "auint8", 0x4004: "auint16", 0x4006: "auint32", 0xFFFF: "string",
}
FORM_NAMES = {0: "none", 1: "range", 2: "enum"}


def read_value(blob, off, dtype):
    """One value of the declared type. Returns (value, new_offset)."""
    if dtype in TYPES:
        fmt, size = TYPES[dtype]
        if off + size > len(blob):
            raise ValueError("truncated")
        return struct.unpack(fmt, blob[off:off + size])[0], off + size
    if dtype == 0xFFFF:                      # PTP string
        n = blob[off]
        off += 1
        if n == 0:
            return "", off
        raw = blob[off:off + n * 2]
        return raw.decode("utf-16-le", "replace").rstrip("\x00"), off + n * 2
    if dtype in (0x4002, 0x4004, 0x4006):    # array
        elem = {0x4002: 0x0002, 0x4004: 0x0004, 0x4006: 0x0006}[dtype]
        (count,) = struct.unpack("<I", blob[off:off + 4])
        off += 4
        vals = []
        for _ in range(count):
            v, off = read_value(blob, off, elem)
            vals.append(v)
        return vals, off
    raise ValueError(f"unhandled data type 0x{dtype:04x}")


def parse_all(blob):
    """Decode the whole dataset into {code: descriptor}."""
    if len(blob) < 4:
        return {}
    # Two uint32s of header, not one: the descriptor count and a second word
    # that is zero on this body. Starting at offset 4 makes the first code read
    # as 0x0000 and the whole walk aborts on the first descriptor.
    (count,) = struct.unpack("<I", blob[0:4])
    off = 8
    out = {}
    for _ in range(count):
        try:
            code, dtype = struct.unpack("<HH", blob[off:off + 4])
            getset = blob[off + 4]
            enabled = blob[off + 5]
            off += 6
            default, off = read_value(blob, off, dtype)
            current, off = read_value(blob, off, dtype)
            form = blob[off]
            off += 1
            desc = {"code": code, "type": dtype,
                    "type_name": TYPE_NAMES.get(dtype, f"0x{dtype:04x}"),
                    "writable": bool(getset), "enabled": bool(enabled),
                    "default": default, "value": current,
                    "form": FORM_NAMES.get(form, str(form))}
            if form == 1:
                desc["min"], off = read_value(blob, off, dtype)
                desc["max"], off = read_value(blob, off, dtype)
                desc["step"], off = read_value(blob, off, dtype)
            elif form == 2:
                (n,) = struct.unpack("<H", blob[off:off + 2])
                off += 2
                choices = []
                for _ in range(n):
                    v, off = read_value(blob, off, dtype)
                    choices.append(v)
                desc["choices"] = choices
            out[code] = desc
        except (ValueError, struct.error, IndexError):
            break
    return out


def summarise(desc):
    """One readable line for a descriptor."""
    flags = ("rw" if desc["writable"] else "ro") + ("" if desc["enabled"] else " GATED")
    extra = ""
    if desc["form"] == "range":
        extra = f"  [{desc['min']}..{desc['max']} step {desc['step']}]"
    elif desc["form"] == "enum":
        ch = desc["choices"]
        shown = ", ".join(str(c) for c in ch[:8])
        extra = f"  {{{shown}{', ...' if len(ch) > 8 else ''}}} ({len(ch)})"
    return (f"0x{desc['code']:04x}  {desc['type_name']:<8} {flags:<10} "
            f"= {desc['value']!r}{extra}")
