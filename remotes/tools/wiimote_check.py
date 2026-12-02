#!/usr/bin/env python3
"""Calibrate the Wii Remote and watch what it reports.

    python3 tools/wiimote_check.py --calibrate     # guided: six still poses (+ three quarter turns with a Motion Plus)
    python3 tools/wiimote_check.py 30              # watch buttons and the estimated yaw / pitch / roll for 30 s

The calibration is saved per remote in ~/.config/remotes/wiimote.json and used by wiimote_remote.py.
The remote buzzes each time a step is captured. Ctrl-C stops.
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from common.wiimote import Wiimote, Calibrator, BUTTON_NAMES, CONFIG   # noqa: E402

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument("seconds", nargs="?", type=float, default=0.0, help="watch for this long (0 = until Ctrl-C)")
ap.add_argument("--calibrate", action="store_true")
args = ap.parse_args()

wm = Wiimote()
wm.scan(force=True)
if not wm.connected:
    sys.exit("no Wii Remote found (connect it in Bluetooth first: press 1+2 or the red sync button)")
print(f"Wii Remote {wm.uniq}  battery {wm.battery()}%  Motion Plus: {'yes' if wm.has_gyro else 'no'}  "
      f"calibrated: accel {'yes' if wm.cal.accel_ok else 'NO'}, gyro {'yes' if wm.cal.gyro_ok else 'NO'}")
try:
    if args.calibrate:
        cal = Calibrator(wm)
        last = None
        while not cal.done:
            wm.poll()
            if cal.prompt != last:
                last = cal.prompt
                print(last, flush=True)
            time.sleep(0.01)
        print(f"config: {CONFIG}")
        print("accel offset", [round(v, 1) for v in wm.cal.accel_offset], "scale", [round(v, 1) for v in wm.cal.accel_scale],
              "map", wm.cal.accel_map)
        if wm.has_gyro:
            print("gyro map", wm.cal.gyro_map, "bias", [round(v) for v in wm.cal.gyro_bias])
        print("\nnow watching; Ctrl-C to stop\n")
    t_end = time.time() + args.seconds if args.seconds else None
    last_print = 0.0
    while t_end is None or time.time() < t_end:
        for code, val in wm.poll():
            print(f"  {BUTTON_NAMES.get(code, code)} {'down' if val else 'up'}")
        if time.time() - last_print > 0.2:
            last_print = time.time()
            o = wm.orient
            up = o.up or (0, 0, 0)
            print(f"yaw {o.yaw:+7.1f}{'' if o.has_yaw else '(n/a)'}  pitch {o.pitch:+6.1f}  roll {o.roll:+6.1f}   "
                  f"|g| {sum(c * c for c in up) ** 0.5:4.2f}  rate {' '.join(f'{r:+6.1f}' for r in o.rate)} deg/s",
                  flush=True)
        time.sleep(0.01)
except KeyboardInterrupt:
    pass
finally:
    wm.close()
