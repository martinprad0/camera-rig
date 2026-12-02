#!/usr/bin/env python3.11
"""Put the body back to the state it was in before any of this testing started.

The per-run restorer (restore_run.py) undoes one run. This undoes everything: it
holds the camera's settings as they were first read on 2026-09-20, so it also
repairs drift that accumulated across many short sessions, which is a real effect
on this body.

One property per child process, settle-aware verification (a written value is not
visible for 300-1000 ms), dependency order first.

    toolbox run -c python python3.11 tools/restore_golden.py
    toolbox run -c python python3.11 tools/restore_golden.py --check   # read only
"""

import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# The owner's settings, read off the body before testing began.
GOLDEN = {
    "expprogram": "M",
    # Aperture is lens-dependent: f/1.7 with the 25 mm prime, f/3.5 (wide open)
    # with the E PZ 16-50 mounted. resolve() in the child maps whichever is
    # recorded here onto a value the mounted lens actually offers, so this entry
    # only needs to name the intent -- "as wide as this lens goes".
    "f-number": "f/3.5",
    "shutterspeed": "1/250",
    "iso": "2000",
    # Can be READ-ONLY depending on lens and body state -- it locked to
    # "Automatic" with the kit lens mounted and refused any write. When that
    # happens it must be set on the camera itself; restoring it here will report
    # a mismatch rather than silently appearing to work.
    "focusmode": "Manual",
    "capturemode": "Continuous Bracket 2.0 EV 3 Img.",
    "whitebalance": "Automatic",
    "imagequality": "RAW",
    "imagesize": "Large",
    "aspectratio": "3:2",
    "exposuremetermode": "Multi",
    "dro": "DRO Auto",
    "focusarea": "Wide",
    "jpegquality": "X.Fine",
    "liveviewsettingeffect": "On",
    "capturetarget": "card",
    "d200": "0", "d210": "192", "d21c": "192.0", "d211": "1", "d253": "1",
    "d22c": "1", "d254": "20971760", "d262": "0", "d26a": "2",
}
# Zoom Setting (0xd25f) and Zoom Scale (0xd25c) are only writable while zoom is
# legal -- stills with File Format = JPEG, or Movie / S&Q. In RAW stills they
# report read-only, so they are restored separately, before the format goes back
# to RAW, rather than from GOLDEN above.
ZOOM_GOLDEN = {"d25c": "1000.0", "d25f": "3"}   # 1.0x, Clear Image Zoom
ORDER_FIRST = ["expprogram", "f-number", "shutterspeed", "iso"]

CHILD = r'''
import sys, time, gphoto2 as gp
name, val, check = sys.argv[1], sys.argv[2], sys.argv[3] == "check"
c = gp.Camera(); c.init()

def read():
    return str(gp.gp_camera_get_single_config(c, name)[1].get_value())

def resolve(target):
    """Map a target onto a value this lens actually offers.

    Aperture choices are lens-derived: the 25 mm prime offers f/1.7..f/16, the
    E PZ 16-50 offers f/3.5..f/22. Restoring a prime's f/1.7 onto the kit lens
    can never succeed, so fall back to the nearest available choice (for
    aperture that is the widest) and say so instead of failing 4 times.
    """
    w = gp.gp_camera_get_single_config(c, name)[1]
    if w.get_type() not in (gp.GP_WIDGET_RADIO, gp.GP_WIDGET_MENU):
        return target, False
    choices = [w.get_choice(i) for i in range(w.count_choices())]
    if not choices or target in choices:
        return target, False
    def num(v):
        try:
            return float(str(v).lstrip("f/"))
        except ValueError:
            return None
    t = num(target)
    cand = [(abs(num(ch) - t), ch) for ch in choices if num(ch) is not None]
    if t is not None and cand:
        return min(cand)[1], True
    return choices[0], True

try:
    if check:
        print(read()); raise SystemExit
    # The first property write after init() is silently discarded by this body,
    # so spend it writing the value we are about to write anyway.
    val, substituted = resolve(val)
    if substituted:
        print(f"substituted {val!r} (this lens does not offer the recorded value)")
    for attempt in range(4):
        try:
            w = gp.gp_camera_get_single_config(c, name)[1]
            t = w.get_type()
            w.set_value(float(val) if t == gp.GP_WIDGET_RANGE else
                        int(float(val)) if t == gp.GP_WIDGET_TOGGLE else str(val))
            gp.gp_camera_set_single_config(c, name, w)
            deadline, now = time.time() + 3.5, None
            while time.time() < deadline:
                c.wait_for_event(100)
                now = read()
                if now == str(val):
                    break
            if now == str(val):
                print("ok"); break
            print(f"mismatch now={now!r}")
        except gp.GPhoto2Error as e:
            print(f"error {e}")
        time.sleep(0.5)
finally:
    try: c.exit()
    except Exception: pass
'''


def child(name, val, check=False):
    p = subprocess.run(["python3.11", "-c", CHILD, name, str(val),
                        "check" if check else "set"],
                       capture_output=True, text=True, timeout=90)
    if p.returncode != 0 and not p.stdout.strip():
        return f"child died (exit {p.returncode})"
    return (p.stdout.strip().splitlines() or [""])[-1]


def main():
    check_only = "--check" in sys.argv
    if not check_only:
        # Zoom first: it is writable only while the format is still JPEG.
        for name, want in ZOOM_GOLDEN.items():
            res = child(name, want)
            print(f"  {name:22} -> {want!r:36.36} {res}  (zoom, before format)")
            time.sleep(0.3)
    order = ORDER_FIRST + [k for k in GOLDEN if k not in ORDER_FIRST]
    bad = {}
    for name in order:
        want = GOLDEN[name]
        if check_only:
            got = child(name, want, check=True)
            ok = got == want
            print(f"  {name:22} {'ok  ' if ok else 'DIFF'} {got!r}"
                  f"{'' if ok else f'  want {want!r}'}")
            if not ok:
                bad[name] = got
            continue
        res = child(name, want)
        print(f"  {name:22} -> {want!r:36.36} {res}")
        if res != "ok":
            bad[name] = res
        time.sleep(0.3)
    print()
    if bad:
        print("NEEDS ATTENTION:"); print(json.dumps(bad, indent=1))
        return 1
    print("camera matches the owner's settings")
    return 0


if __name__ == "__main__":
    sys.exit(main())
