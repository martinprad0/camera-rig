#!/usr/bin/env python3
"""Print every button and axis event from the PS2 pad, so the mapping can be learned.

    python3 tools/pad_learn.py [seconds]        # default 30

Press each control in turn: left stick (left, right, up, down), L1, R1, L2, R2, Select, Start,
face buttons, d-pad. Stick axes are reported once per direction, not as a stream.
Read-only; the gimbal is not touched.
"""
import os, select, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from common.pad import find_pads, open_pads, read_events, EV_KEY, EV_ABS

ABS = {0: "ABS_X", 1: "ABS_Y", 2: "ABS_Z", 5: "ABS_RZ", 16: "HAT0X", 17: "HAT0Y"}
seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 30.0
paths = find_pads()
if not paths:
    sys.exit("no PS2 adapter found")
print("watching", paths, f"for {seconds:.0f}s -- press the controls now", flush=True)
fds = dict(zip(open_pads(paths), paths))
seen, centre, ranges = set(), {}, {}
end = time.time() + seconds
while time.time() < end:
    ready, _, _ = select.select(list(fds), [], [], 0.5)
    for fd in ready:
        for typ, code, val in read_events(fd):
            node = fds[fd].rsplit("/", 1)[-1]
            if typ == EV_ABS:
                lo, hi = ranges.get(code, (val, val)); ranges[code] = (min(lo, val), max(hi, val))
            if typ == EV_KEY:
                if val == 1:
                    print(f"  [{node}] BUTTON code {code:3d}", flush=True)
            elif typ == EV_ABS and code in (16, 17):
                if val:
                    print(f"  [{node}] DPAD   {ABS[code]} {val:+d}", flush=True)
            elif typ == EV_ABS:
                centre.setdefault(code, 127)
                off = val - centre[code]
                if abs(off) > 45 and (code, off > 0) not in seen:
                    seen.add((code, off > 0))
                    print(f"  [{node}] STICK  {ABS.get(code, code)} = {val} ({'+' if off > 0 else '-'})", flush=True)
print("axis ranges seen (code: min..max):",
      {ABS.get(c, c): f"{lo}..{hi}" for c, (lo, hi) in sorted(ranges.items())} or "none -- no axis moved")
print("done")
