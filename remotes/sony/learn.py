#!/usr/bin/env python3
"""Log raw events from the PSX adapter so the button mapping can be learned.

The 0810:0001 "Twin USB Joystick" adapter exposes two identical event devices,
one per controller port, and clone adapters differ in which BTN_* code each
face button reports. Guessing would risk mapping, say, Square onto record, so
this watches both devices and prints what actually fires.
"""

import selectors
import sys
import time

import evdev
from evdev import ecodes

DEADZONE = 40          # the adapter idles at 127 and reports flat=15


def main():
    seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 60.0
    devices = [evdev.InputDevice(p) for p in evdev.list_devices()]
    pads = [d for d in devices if "Joystick" in d.name or "PSX" in d.name]
    if not pads:
        print("no adapter found")
        return 1
    sel = selectors.DefaultSelector()
    for d in pads:
        sel.register(d, selectors.EVENT_READ)
        print(f"watching {d.path}  {d.name!r}")
    print(f"\nlogging for {seconds:.0f} s -- press the buttons now\n", flush=True)

    seen_axes = {}
    deadline = time.time() + seconds
    while time.time() < deadline:
        for key, _ in sel.select(timeout=1.0):
            for ev in key.fileobj.read():
                dev = key.fileobj.path.rsplit("/", 1)[-1]
                if ev.type == ecodes.EV_KEY:
                    name = ecodes.BTN.get(ev.code, f"code{ev.code}")
                    if isinstance(name, list):
                        name = name[0]
                    state = {1: "PRESS", 0: "release", 2: "hold"}.get(ev.value, ev.value)
                    if state == "PRESS":
                        print(f"  [{dev}] BUTTON {ev.code:<4} {name:<12} {state}",
                              flush=True)
                elif ev.type == ecodes.EV_ABS:
                    name = ecodes.ABS.get(ev.code, f"abs{ev.code}")
                    if ev.code in (ecodes.ABS_HAT0X, ecodes.ABS_HAT0Y):
                        if ev.value != 0:
                            print(f"  [{dev}] DPAD   {name} = {ev.value:+d}", flush=True)
                        continue
                    # sticks: report only meaningful excursions, once per direction
                    off = ev.value - 127
                    if abs(off) > DEADZONE:
                        tag = (ev.code, off > 0)
                        if seen_axes.get(tag) != True:
                            seen_axes[tag] = True
                            print(f"  [{dev}] STICK  {name} = {ev.value} "
                                  f"({'+' if off > 0 else '-'})", flush=True)
                    elif abs(off) < 20:
                        seen_axes.pop((ev.code, True), None)
                        seen_axes.pop((ev.code, False), None)
    print("\ndone")
    return 0


if __name__ == "__main__":
    sys.exit(main())
