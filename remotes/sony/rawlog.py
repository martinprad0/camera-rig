#!/usr/bin/env python3
"""Unfiltered event dump from the PSX adapter, plus a summary of codes seen.

The filtered logger showed only ABS_X/ABS_Y and no buttons at all, which is what
a PS2 pad in DIGITAL mode looks like through these adapters: the d-pad arrives
as the X/Y axes and the analog sticks report nothing. This prints every event so
that assumption can be checked rather than believed.
"""
import selectors, sys, time
from collections import Counter
import evdev
from evdev import ecodes

seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 40.0
pads = [evdev.InputDevice(p) for p in evdev.list_devices()]
pads = [d for d in pads if "Joystick" in d.name or "PSX" in d.name]
sel = selectors.DefaultSelector()
for d in pads:
    sel.register(d, selectors.EVENT_READ)
    print(f"watching {d.path} {d.name!r}")
print(f"\n{seconds:.0f} s, EVERYTHING (EV_SYN suppressed)\n", flush=True)

def name_of(v):
    """ecodes values may be a str, an int, or a list/tuple of aliases."""
    if isinstance(v, (list, tuple)):
        return "/".join(str(x) for x in v)
    return str(v)


seen = Counter()
deadline = time.time() + seconds
while time.time() < deadline:
    for key, _ in sel.select(timeout=1.0):
        for ev in key.fileobj.read():
            if ev.type == ecodes.EV_SYN:
                continue
            dev = key.fileobj.path.rsplit("/", 1)[-1]
            tname = name_of(ecodes.EV.get(ev.type, ev.type))
            if ev.type == ecodes.EV_KEY:
                cname = ecodes.BTN.get(ev.code, ecodes.KEY.get(ev.code, ev.code))
                # ecodes maps some codes to a list OR a tuple of aliases; a bare
                # format of either raises TypeError and kills the whole log.
                cname = name_of(cname)
                print(f"  [{dev}] {tname:<8} {ev.code:<5} {cname:<20} value={ev.value}",
                      flush=True)
                seen[(dev, tname, ev.code, str(cname))] += 1
            elif ev.type == ecodes.EV_ABS:
                cname = name_of(ecodes.ABS.get(ev.code, ev.code))
                print(f"  [{dev}] {tname:<8} {ev.code:<5} {cname:<20} value={ev.value}",
                      flush=True)
                seen[(dev, tname, ev.code, str(cname))] += 1
            else:
                print(f"  [{dev}] {tname:<8} {ev.code:<5} value={ev.value}", flush=True)
                seen[(dev, tname, ev.code, "")] += 1

print("\n=== summary: codes seen ===")
for (dev, tname, code, cname), n in sorted(seen.items(), key=lambda kv: -kv[1]):
    print(f"  [{dev}] {tname:<8} {code:<5} {cname:<20} x{n}")
