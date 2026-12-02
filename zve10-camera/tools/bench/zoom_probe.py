#!/usr/bin/env python3.11
"""Can we switch stills <-> Movie <-> S&Q over USB, and does that unlock zoom?

Two questions in one run, because they share a gate.

1. SHOOT MODE. `expprogram` carries all 25 modes including Movie (P/A/S/M/Scene)
   and Movie S&Q Motion (P/A/S/M). Earlier runs timed those transitions but never
   verified the readback, and this body both discards the first write of a session
   and lags reads by up to a second -- so "the write returned" proved nothing.
   Here every transition is confirmed against a fresh read before it counts.

2. ZOOM. On the ZV-E10 the zoom in question is Clear Image / Digital Zoom, a
   sensor crop. It is unavailable for RAW stills (you cannot crop a raw file) and
   available for JPEG stills and in Movie/S&Q. So the zoom surface reading
   read-only with a degenerate 0..0 range does NOT mean the camera cannot zoom --
   it means we looked while the camera was set to RAW. This walks the four states
   and re-reads the whole zoom surface in each.

Each state runs in its OWN child process: writing a property whose range is
degenerate segfaults libgphoto2 (0xd2dc and 0xd2d1 both did), so a bad state must
not take the run down.

Crossing into Movie/S&Q is NOT reversible -- it resets the exposure triple, drive
mode and file format. Put the body back afterwards with:

    toolbox run -c python python3.11 tools/restore_golden.py

    toolbox run -c python python3.11 tools/bench/zoom_probe.py
"""

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RESULTS = ROOT / "results"

# (state id, description, {gate property: value})
STATES = [
    ("stills-raw",  "stills, RAW (zoom should be unavailable)",
     {"expprogram": "M", "imagequality": "RAW"}),
    ("stills-jpeg", "stills, JPEG only (zoom should be available)",
     {"expprogram": "M", "imagequality": "JPEG"}),
    ("movie",       "Movie (M)",
     {"expprogram": "Movie (M)"}),
    ("sq",          "Movie S&Q Motion (M)",
     {"expprogram": "Movie S&Q Motion (M)"}),
]

# The whole zoom surface, read in every state.
ZOOM_NODES = ["zoom", "d214", "d25b", "d25c", "d25d", "d25f", "d260", "d2dd"]

CHILD = r'''
import json, sys, time
import gphoto2 as gp

state, gates_json = sys.argv[1], sys.argv[2]
gates = json.loads(gates_json)
ZOOM = ["zoom", "d214", "d25b", "d25c", "d25d", "d25f", "d260", "d2dd"]

def widget(c, name):
    return c.get_config().get_child_by_name(name)

def read(c, name):
    return str(gp.gp_camera_get_single_config(c, name)[1].get_value())

def put(c, name, v):
    w = gp.gp_camera_get_single_config(c, name)[1]
    t = w.get_type()
    w.set_value(float(v) if t == gp.GP_WIDGET_RANGE else
                int(float(v)) if t == gp.GP_WIDGET_TOGGLE else str(v))
    gp.gp_camera_set_single_config(c, name, w)

def settle(c, name, want, timeout=6.0):
    """A write is not visible for 300-1000 ms on this body. Poll, never sleep."""
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < timeout:
        c.wait_for_event(120)
        if read(c, name) == str(want):
            return round((time.perf_counter() - t0) * 1000, 1)
    return None

def shape(cfg, name):
    """Read one node from an ALREADY-FETCHED config tree.

    Never call get_config() per node: eight back-to-back full-tree reads
    segfault the Sony driver (reproduced, exit 139). Fetch the tree once, read
    every node off it, and only refetch after a write."""
    try:
        w = cfg.get_child_by_name(name)
    except gp.GPhoto2Error as e:
        return {"present": False, "why": str(e)}
    d = {"readonly": bool(w.get_readonly()), "value": str(w.get_value())}
    t = w.get_type()
    if t == gp.GP_WIDGET_RANGE:
        lo, hi, st = w.get_range()
        d["range"] = [lo, hi, st]
        # A 0..0 range means the control is inert AND writing it segfaults.
        d["degenerate"] = (lo == hi == 0.0)
    elif t in (gp.GP_WIDGET_RADIO, gp.GP_WIDGET_MENU):
        d["choices"] = [w.get_choice(i) for i in range(w.count_choices())]
    return d

out = {"state": state, "gates_requested": gates}
c = gp.Camera(); c.init()
try:
    # Spend the silently-discarded first write on something that changes nothing.
    try:
        put(c, "whitebalance", read(c, "whitebalance")); time.sleep(0.7)
    except gp.GPhoto2Error:
        pass

    applied = {}
    for name, val in gates.items():
        before = read(c, name)
        try:
            put(c, name, val)
        except gp.GPhoto2Error as e:
            applied[name] = {"error": str(e)}; continue
        ms = settle(c, name, val)
        applied[name] = {"from": before, "to": val, "settle_ms": ms,
                         "confirmed": ms is not None, "now": read(c, name)}
        time.sleep(0.5)
    out["gates"] = applied
    out["all_gates_confirmed"] = all(g.get("confirmed") for g in applied.values())

    time.sleep(1.0)
    cfg = c.get_config()
    out["zoom_surface"] = {n: shape(cfg, n) for n in ZOOM}

    # Zoom Setting (0xd25f): 1 / 3 / 4. If it opened up, try selecting a
    # crop-zoom mode and see whether Zoom Scale (0xd25c) can then move.
    zs = out["zoom_surface"].get("d25f", {})
    if not zs.get("readonly", True):
        trials = {}
        for val in ("3", "4"):
            if val not in zs.get("choices", []):
                continue
            try:
                put(c, "d25f", val)
                ms = settle(c, "d25f", val, 5.0)
                cfg2 = c.get_config()
                trials[val] = {"settle_ms": ms, "now": read(c, "d25f"),
                               "zoom_enable_d25b": read(c, "d25b"),
                               "zoom_scale_d25c": read(c, "d25c"),
                               "zoom_op_d2dd": shape(cfg2, "d2dd"),
                               "zoom_type_d260": read(c, "d260")}
            except gp.GPhoto2Error as e:
                trials[val] = {"error": str(e)}
            time.sleep(0.6)
        out["zoom_setting_trials"] = trials
        try:
            put(c, "d25f", zs["value"]); settle(c, "d25f", zs["value"], 4.0)
        except gp.GPhoto2Error:
            pass

    # Only drive Zoom Operation if its range is real -- writing a degenerate
    # RANGE widget is what segfaulted 0xd2dc and 0xd2d1.
    op = out["zoom_surface"].get("d2dd", {})
    if not op.get("readonly", True) and not op.get("degenerate", True):
        lo, hi, st = op["range"]
        moves = []
        for target in (hi, lo):
            scale_before = read(c, "d25c")
            t0 = time.perf_counter()
            try:
                put(c, "d2dd", target)
            except gp.GPhoto2Error as e:
                moves.append({"to": target, "error": str(e)}); continue
            call_ms = (time.perf_counter() - t0) * 1000
            time.sleep(1.2)
            moves.append({"to": target, "call_ms": round(call_ms, 1),
                          "zoom_scale": [scale_before, read(c, "d25c")],
                          "zoom_bar_d25d": read(c, "d25d")})
        out["zoom_operation_moves"] = moves
        try:
            put(c, "d2dd", 0.0)
        except gp.GPhoto2Error:
            pass
finally:
    try: c.exit()
    except Exception: pass
print(json.dumps(out))
'''


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", nargs="*")
    args = ap.parse_args()
    RESULTS.mkdir(exist_ok=True)
    path = RESULTS / f"zoom-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"

    with path.open("w") as fh:
        for state, desc, gates in STATES:
            if args.only and state not in args.only:
                continue
            print(f"\n=== {state}: {desc}", file=sys.stderr)
            p = subprocess.run(["python3.11", "-c", CHILD, state, json.dumps(gates)],
                               capture_output=True, text=True, timeout=300)
            line = p.stdout.strip().splitlines()[-1] if p.stdout.strip() else ""
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                rec = {"state": state, "crashed": True,
                       "returncode": p.returncode,
                       "stderr": p.stderr.strip()[-400:]}
            rec["description"] = desc
            fh.write(json.dumps(rec) + "\n"); fh.flush()

            if rec.get("crashed"):
                print(f"  CRASHED rc={rec['returncode']}", file=sys.stderr)
                continue
            for name, g in rec.get("gates", {}).items():
                if "error" in g:
                    print(f"  gate {name}: ERROR {g['error']}", file=sys.stderr)
                    continue
                verdict = (f"CONFIRMED in {g['settle_ms']} ms" if g["confirmed"]
                           else f"NOT APPLIED (still {g['now']!r})")
                print(f"  gate {name}: {g['from']!r} -> {g['to']!r}  {verdict}",
                      file=sys.stderr)
            z = rec.get("zoom_surface", {})
            print(f"  Zoom Enable (d25b)  = {z.get('d25b', {}).get('value')}"
                  f"   Zoom Setting (d25f) = {z.get('d25f', {}).get('value')}"
                  f" {'[writable]' if z.get('d25f', {}).get('readonly') is False else '[read-only]'}",
                  file=sys.stderr)
            print(f"  Zoom Scale  (d25c)  = {z.get('d25c', {}).get('value')}"
                  f"  range {z.get('d25c', {}).get('range')}", file=sys.stderr)
            print(f"  Zoom Operation (d2dd) range {z.get('d2dd', {}).get('range')}"
                  f" degenerate={z.get('d2dd', {}).get('degenerate')}", file=sys.stderr)
            if "zoom_setting_trials" in rec:
                print(f"  zoom setting trials: {json.dumps(rec['zoom_setting_trials'])}",
                      file=sys.stderr)
            if "zoom_operation_moves" in rec:
                print(f"  ZOOM MOVES: {json.dumps(rec['zoom_operation_moves'])}",
                      file=sys.stderr)
            time.sleep(1.5)

    print(f"\n-> {path}", file=sys.stderr)
    print("Crossing into Movie/S&Q is not reversible. Restore with:\n"
          "  toolbox run -c python python3.11 tools/restore_golden.py", file=sys.stderr)


if __name__ == "__main__":
    main()
