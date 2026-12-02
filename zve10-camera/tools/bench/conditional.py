#!/usr/bin/env python3.11
"""Find the properties that are locked until another property unlocks them.

A flat read of the config tree is misleading: `colortemperature`,
`exposurecompensation` and `AF Area Position` all report read-only, which reads
like "the camera cannot do this over USB". They are not read-only -- they are
GATED. Set White Balance to Color Temperature and `colortemperature` becomes
writable; set Focus Area to Flexible Spot and the AF point becomes addressable,
which is how a phone app implements tap-to-focus.

So for each pair below: look at the dependent property, set the gate, look
again, and if it opened up, time a write to it. Then put both back.

Each case runs in its OWN child process. libgphoto2's Sony driver segfaults
often enough that one bad case must not take the rest of the run, or the
restore, with it.

    toolbox run -c python python3.11 tools/bench/conditional.py
"""

import argparse
import json
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RESULTS = ROOT / "results"

# (case id, gate property, gate value, dependent property, two values to write)
CASES = [
    ("wb-colortemp", "whitebalance", "Color Temperature",
     "colortemperature", ["5500", "6500"]),
    ("flexspot-afpoint", "focusarea", "Flexible Spot: L",
     "d2dc", ["100", "200"]),
    ("flexspot-spotarea", "focusarea", "Flexible Spot: L",
     "spotfocusarea", ["320 240", "480 360"]),
    ("mf-focusdrive", "focusmode", "Manual",
     "d2d1", ["1", "2"]),
    ("sdram-pcsavesize", "capturetarget", "sdram",
     "pcsaveimgsize", ["Original", "2M"]),
    ("sdram-pcsaveformat", "capturetarget", "sdram",
     "pcsaveimgformat", ["RAW Only", "JPEG"]),
    # P mode is the only one where exposure compensation means anything.
    ("pmode-expcomp", "expprogram", "P",
     "exposurecompensation", ["0", "1000"]),
]

CHILD = r'''
import json, sys, time, statistics
import gphoto2 as gp

case, gate, gate_val, dep, vals = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5:]
N = 5

def shape(camera, name):
    """What the body currently says about this property."""
    try:
        w = camera.get_config().get_child_by_name(name)
    except gp.GPhoto2Error as e:
        return {"present": False, "why": str(e)}
    d = {"present": True, "readonly": bool(w.get_readonly()),
         "type": w.get_type(), "value": str(w.get_value())}
    if w.get_type() == gp.GP_WIDGET_RANGE:
        lo, hi, st = w.get_range()
        d["range"] = [lo, hi, st]
        d["range_is_degenerate"] = (lo == hi == 0.0)
    elif w.get_type() in (gp.GP_WIDGET_RADIO, gp.GP_WIDGET_MENU):
        d["choices"] = [w.get_choice(i) for i in range(w.count_choices())]
    return d

def coerce(w, v):
    t = w.get_type()
    return float(v) if t == gp.GP_WIDGET_RANGE else int(float(v)) if t == gp.GP_WIDGET_TOGGLE else str(v)

def put(camera, name, v):
    w = gp.gp_camera_get_single_config(camera, name)[1]
    w.set_value(coerce(w, v))
    gp.gp_camera_set_single_config(camera, name, w)

out = {"case": case, "gate": gate, "gate_value": gate_val, "dependent": dep}
camera = gp.Camera(); camera.init()
try:
    gate_original = str(camera.get_config().get_child_by_name(gate).get_value())
    out["gate_original"] = gate_original
    out["before"] = shape(camera, dep)

    put(camera, gate, gate_val); time.sleep(0.8)
    out["gate_readback"] = str(camera.get_config().get_child_by_name(gate).get_value())
    out["after"] = shape(camera, dep)

    unlocked = (out["before"].get("readonly") and not out["after"].get("readonly")) or \
               (out["before"].get("range_is_degenerate") and not out["after"].get("range_is_degenerate"))
    out["unlocked"] = bool(unlocked)

    if out["after"].get("present") and not out["after"].get("readonly"):
        dep_original = out["after"]["value"]
        lat = []
        try:
            for i in range(N + 1):
                v = vals[i % len(vals)]
                t0 = time.perf_counter()
                put(camera, dep, v)
                dt = (time.perf_counter() - t0) * 1000
                if i: lat.append(dt)
                time.sleep(0.35)
            out["readback"] = str(camera.get_config().get_child_by_name(dep).get_value())
        except gp.GPhoto2Error as e:
            out["write_error"] = str(e)
        if lat:
            s = sorted(lat)
            out["write_ms"] = {"n": len(s), "min": round(s[0], 2),
                               "median": round(statistics.median(s), 2),
                               "max": round(s[-1], 2)}
        try:
            put(camera, dep, dep_original); time.sleep(0.4)
            out["dep_restored"] = str(camera.get_config().get_child_by_name(dep).get_value()) == dep_original
        except gp.GPhoto2Error as e:
            out["dep_restored"] = f"error: {e}"

    for attempt in range(3):
        try:
            put(camera, gate, gate_original); time.sleep(0.5)
            now = str(camera.get_config().get_child_by_name(gate).get_value())
            out["gate_restored"] = (now == gate_original) or f"now={now}"
            if now == gate_original: break
        except gp.GPhoto2Error as e:
            out["gate_restored"] = f"error: {e}"
finally:
    try: camera.exit()
    except Exception: pass
print(json.dumps(out))
'''


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", nargs="*")
    args = ap.parse_args()
    RESULTS.mkdir(exist_ok=True)
    path = RESULTS / f"conditional-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"

    with path.open("w") as out:
        for case, gate, gval, dep, vals in CASES:
            if args.only and case not in args.only:
                continue
            print(f"--- {case}: set {gate}={gval!r}, then try {dep}", file=sys.stderr)
            p = subprocess.run(["python3.11", "-c", CHILD, case, gate, gval, dep, *vals],
                               capture_output=True, text=True, timeout=180)
            line = p.stdout.strip().splitlines()[-1] if p.stdout.strip() else ""
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                rec = {"case": case, "gate": gate, "dependent": dep,
                       "crashed": True, "returncode": p.returncode,
                       "stderr": p.stderr.strip()[-400:]}
            out.write(json.dumps(rec) + "\n"); out.flush()
            if rec.get("crashed"):
                print(f"    CRASHED rc={rec['returncode']}: {rec['stderr'][-160:]}",
                      file=sys.stderr)
            else:
                verdict = ("UNLOCKED" if rec.get("unlocked") else
                           "writable already" if not rec.get("after", {}).get("readonly", True)
                           else "still locked")
                w = rec.get("write_ms", {}).get("median")
                print(f"    {verdict}"
                      f"{f' | write {w} ms' if w else ''}"
                      f" | gate restored: {rec.get('gate_restored')}", file=sys.stderr)
            time.sleep(1.0)
    print(f"\n-> {path}")


if __name__ == "__main__":
    main()
