#!/usr/bin/env python3.11
"""Watch the lens telemetry live and print every change. Read-only, safe.

Purpose: find out whether this body reports the zoom position of a power-zoom
lens at all. Over PTP we can neither drive the E PZ 16-50's motor nor set a zoom
scale, but `focalposition` (0..100) and `d25d` Zoom Bar Info might still TRACK
the lens when it is moved by hand. If they do, the position is readable and only
the write path is missing; if they never move, the body does not report it.

Run this, then work the zoom lever (or the ring) on the lens for the duration.

    toolbox run -c python python3.11 tools/watch_lens.py --seconds 30

It never writes anything, so it cannot change a setting or wedge the body. It
deliberately does NOT read 0xd2dd Zoom Operation: reading that node segfaults
libgphoto2 once zoom is enabled.
"""

import argparse
import json
import time
from pathlib import Path

import gphoto2 as gp

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "results"

WATCH = {
    "focalposition": "Focal Position 0-100",
    "d24c": "Focal Position (vendor)",
    "d25d": "Zoom Bar Info",
    "d25c": "Zoom Scale",
    "d25b": "Zoom Enable Status",
    "d260": "Zoom Type Status",
    "f-number": "Aperture (varies with zoom on a kit lens)",
    "d25f": "Zoom Setting",
}


def read(camera, name):
    try:
        return str(gp.gp_camera_get_single_config(camera, name)[1].get_value())
    except gp.GPhoto2Error as e:
        return f"<{e}>"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=30.0)
    ap.add_argument("--hz", type=float, default=6.0)
    args = ap.parse_args()
    RESULTS.mkdir(exist_ok=True)
    path = RESULTS / f"watch-lens-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"

    camera = gp.Camera(); camera.init()
    fh = path.open("w")
    try:
        first = {k: read(camera, k) for k in WATCH}
        fh.write(json.dumps({"record": "start", **first}) + "\n"); fh.flush()
        print("start:")
        for k, v in first.items():
            print(f"  {k:14} {v!r:22} {WATCH[k]}")
        print(f"\nnow move the zoom for {args.seconds:.0f} s "
              f"-- changes print as they happen\n")

        last, changes = dict(first), 0
        t0 = time.perf_counter()
        while time.perf_counter() - t0 < args.seconds:
            camera.wait_for_event(int(1000 / args.hz))
            now = {k: read(camera, k) for k in WATCH}
            diff = {k: (last[k], now[k]) for k in WATCH if now[k] != last[k]}
            if diff:
                changes += 1
                ms = (time.perf_counter() - t0) * 1000
                fh.write(json.dumps({"ms": round(ms, 1),
                                     "changed": {k: v[1] for k, v in diff.items()}})
                         + "\n"); fh.flush()
                print(f"  +{ms/1000:5.1f}s  " + "  ".join(
                    f"{k}: {a!r} -> {b!r}" for k, (a, b) in diff.items()))
                last = now
        fh.write(json.dumps({"record": "end", "changes": changes,
                             "final": last}) + "\n")
        print(f"\n{changes} change event(s).")
        if not changes:
            print("Nothing moved: this body does not report lens zoom position "
                  "over PTP, so the position is not merely unwritable -- it is "
                  "not observable either.")
        else:
            print("Position IS reported. The write path is what is missing, not "
                  "the telemetry.")
    finally:
        fh.close()
        try:
            camera.exit()
        except gp.GPhoto2Error:
            pass
    print(f"\n-> {path}")


if __name__ == "__main__":
    main()
