#!/usr/bin/env python3.11
"""Time every remaining writable value-property, with hand-picked safe values.

This is the wide sweep. `settings_bench.py` walked each property's choice list
and took "the next one", which is fine for ISO but picks landmines elsewhere --
HDR Auto and Multi Frame NR start multi-shot captures, Interval REC starts a
timelapse. Here every property carries an explicit pair of values chosen to be
inert and reversible, and anything that fires the shutter, formats the card or
changes the clock is listed in REFUSED rather than tested.

Same safety rules as settings_bench.py -- paced writes, total budget, per-write
watchdog, a health read between properties, samples flushed as they are taken,
originals written to a sidecar file BEFORE the first write so that
tools/restore_run.py can always put the body back even if this process dies.

    toolbox run -c python python3.11 tools/bench/sweep.py
    toolbox run -c python python3.11 tools/bench/sweep.py --only dro focusarea
"""

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

import gphoto2 as gp

ROOT = Path(__file__).resolve().parents[2]
RESULTS = ROOT / "results"
WARMUP = 1

# name -> (label, value_a, value_b). Both values are safe, inert and reversible.
TARGETS = [
    # --- named nodes that only the newer libgphoto2 (2.5.34) exposes ---
    ("focusarea",             "Focus Area",                    "Wide", "Zone"),
    ("jpegquality",           "JPEG Quality",                  "X.Fine", "Fine"),
    ("liveviewsettingeffect", "Live View Setting Effect",       "On", "Off"),
    ("dro",                   "DRO / Auto HDR",                "DRO Auto", "DRO Lv1"),
    ("capturetarget",         "Capture Target (card/PC)",      "card", "sdram"),
    ("focusmagnifier",        "Focus Magnifier",               "Off", "1"),
    # --- vendor properties with no named equivalent ---
    ("d200", "PC-Remote Exposure Compensation (0xd200)", "0", "500"),
    ("d210", "White Balance CC Filter (G/M shift)",      "192", "196"),
    ("d21c", "White Balance AB Filter (A/B shift)",      "192.0", "196.0"),
    ("d262", "Wireless Flash",                           "0", "1"),
    ("d26a", "Live View Image Quality",                  "2", "1"),
    ("d254", "Focus Magnifier Setting",                  "20971760", "4294967295"),
    # --- vendor twins of properties already timed, to check the two agree ---
    ("d21e", "ISO (vendor 0xd21e)",                      "2000", "1600"),
    ("d22c", "Focus Area (vendor 0xd22c)",               "1", "2"),
    ("d211", "Aspect Ratio (vendor 0xd211)",             "1", "3"),
    ("d253", "File Format Still (vendor 0xd253)",        "1", "2"),
]

# Writable, and deliberately left alone. Timing these is not worth the outcome.
REFUSED = {
    "capture":     "fires the shutter -- measured in capture_bench.py instead",
    "movie":       "starts recording -- measured in capture_bench.py instead",
    "bulb":        "opens the shutter for an unbounded time",
    "autofocus":   "drives the lens -- measured in capture_bench.py instead",
    "manualfocus": "drives the lens -- measured in capture_bench.py instead",
    "opcode":      "sends an arbitrary PTP opcode; no undo, no validation",
    "d223":        "sets the camera clock; would silently rewrite EXIF dates",
    "d24f":        "Interval REC Model -- can start an unattended timelapse",
    "d2ca":        "FormatMedia -- ERASES THE CARD",
    "d2c1":        "ShutterHalfRelease -- button emulation, see buttons_bench.py",
    "d2c2":        "ShutterRelease -- button emulation, see buttons_bench.py",
    "d2c7":        "RequestOneShooting -- button emulation, see buttons_bench.py",
    "d2c8":        "MovieRecButtonHold -- button emulation, see buttons_bench.py",
    "d2d5":        "HFRStandby -- puts the body in high-frame-rate standby",
    "d2d6":        "HFRRecordingCancel",
}


def summarise(xs):
    s = sorted(xs)
    q = lambda p: s[min(len(s) - 1, int(round(p * (len(s) - 1))))]
    return {"n": len(s), "min_ms": round(s[0], 2),
            "median_ms": round(statistics.median(s), 2),
            "p95_ms": round(q(0.95), 2), "max_ms": round(s[-1], 2)}


def coerce(widget, value):
    """A RANGE widget rejects a string and a TOGGLE rejects a float.

    Every value in TARGETS is written as text so the tables stay readable, so
    convert here against the widget's declared type rather than guessing.
    """
    t = widget.get_type()
    if t == gp.GP_WIDGET_RANGE:
        return float(value)
    if t == gp.GP_WIDGET_TOGGLE:
        return int(float(value))
    return str(value)


def set_value(camera, name, value):
    w = gp.gp_camera_get_single_config(camera, name)[1]
    w.set_value(coerce(w, value))
    gp.gp_camera_set_single_config(camera, name, w)


def read_fresh(camera, name):
    return str(camera.get_config().get_child_by_name(name).get_value())


def telemetry(camera):
    """Battery and overheat, so a run that degrades the body leaves evidence."""
    out = {}
    for name, key in (("batterylevel", "battery"), ("d251", "overheat")):
        try:
            out[key] = str(gp.gp_camera_get_single_config(camera, name)[1].get_value())
        except gp.GPhoto2Error:
            out[key] = None
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-n", type=int, default=6)
    ap.add_argument("--delay", type=float, default=0.3)
    ap.add_argument("--budget", type=int, default=260)
    ap.add_argument("--watchdog", type=float, default=6.0)
    ap.add_argument("--only", nargs="*")
    args = ap.parse_args()

    plan = [t for t in TARGETS if not args.only or t[0] in args.only]
    RESULTS.mkdir(exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    path = RESULTS / f"sweep-{stamp}.jsonl"

    camera = gp.Camera()
    camera.init()
    cfg = camera.get_config()

    originals, usable, skipped = {}, [], {}
    for name, label, a, b in plan:
        try:
            w = cfg.get_child_by_name(name)
        except gp.GPhoto2Error:
            skipped[name] = "absent from the config tree"; continue
        if w.get_readonly():
            skipped[name] = f"read-only in the body's current state (= {w.get_value()})"
            continue
        originals[name] = str(w.get_value())
        usable.append((name, label, a, b))

    header = {
        "record": "header", "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "transport": "A (USB, PC Remote)", "firmware": "2.01",
        "libgphoto2": gp.gp_library_version(gp.GP_VERSION_SHORT)[0],
        "metric": "set_single_config round trip (command applied)",
        "n": args.n, "delay_s": args.delay, "budget": args.budget,
        "originals": originals, "skipped": skipped,
        "refused": REFUSED, "telemetry_before": telemetry(camera),
    }
    # Sidecar first: restore_run.py must work even if this process is killed.
    (RESULTS / f"sweep-{stamp}.originals.json").write_text(json.dumps(header, indent=1))

    out = path.open("w")
    out.write(json.dumps(header) + "\n"); out.flush()
    for k, v in skipped.items():
        print(f"  skip {k:12s} {v}", file=sys.stderr)

    writes, aborted = 0, None
    try:
        for name, label, a, b in usable:
            if writes >= args.budget:
                aborted = "write budget exhausted"; break
            lat, err, applied = [], None, None
            for i in range(args.n + WARMUP):
                target = a if i % 2 == 0 else b
                t0 = time.perf_counter()
                try:
                    set_value(camera, name, target)
                except gp.GPhoto2Error as e:
                    err = f"{e}"; break
                dt = (time.perf_counter() - t0) * 1000
                writes += 1
                if dt / 1000 > args.watchdog:
                    aborted = f"{name} write took {dt/1000:.1f}s (watchdog)"; break
                if i >= WARMUP:
                    lat.append(dt)
                    out.write(json.dumps({"prop": name, "i": i - WARMUP,
                                          "ms": round(dt, 2), "to": target}) + "\n")
                    out.flush()
                time.sleep(args.delay)
            # Did the write actually land? A value the body silently drops shows
            # up as a suspiciously fast write, so check rather than assume.
            if lat:
                try:
                    applied = read_fresh(camera, name)
                except gp.GPhoto2Error as e:
                    applied = f"<unreadable: {e}>"
            s = {"record": "summary", "prop": name, "label": label,
                 "alternated": [a, b], "readback": applied,
                 "took_effect": applied in (a, b) if applied else None}
            if err:
                s["error"] = err
            elif lat:
                s.update(summarise(lat))
            else:
                s["error"] = "no samples"
            out.write(json.dumps(s) + "\n"); out.flush()
            flag = "" if s.get("took_effect") in (True, None) else "  <- NOT APPLIED"
            print(f"  {label:44.44s} {s.get('median_ms', s.get('error'))}{flag}",
                  file=sys.stderr)
            if not healthy_enough(camera):
                aborted = f"camera stopped answering after {name}"; break
            if aborted:
                break
    finally:
        out.write(json.dumps({"record": "telemetry_after", **telemetry(camera)}) + "\n")
        out.write(json.dumps({"record": "end", "aborted": aborted,
                              "writes": writes}) + "\n")
        out.close()
        print(f"\n{'ABORTED: ' + aborted if aborted else 'completed'}; "
              f"{writes} writes\n-> {path}\n"
              f"NOW RESTORE:  toolbox run -c python python3.11 "
              f"tools/restore_run.py {path.name}", file=sys.stderr)


def healthy_enough(camera):
    try:
        gp.gp_camera_get_single_config(camera, "batterylevel")
        return True
    except gp.GPhoto2Error:
        return False


if __name__ == "__main__":
    main()
