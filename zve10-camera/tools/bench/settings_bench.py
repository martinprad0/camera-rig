#!/usr/bin/env python3.11
"""Time SetDevicePropValue per property, safely, then revert.

Rewritten after an earlier version froze the camera. It fired ~350 writes in two
minutes with no pacing, alternated `expprogram` (which re-derives the exposure
triple), then segfaulted in libgphoto2 and left a PTP session open. The body
wedged and needed a battery pull.

Safety measures here, all deliberate:
  * writes are PACED (--delay, default 0.25 s) and the total is CAPPED (--budget)
  * few samples per property (--n, default 8) -- enough for a median and a tail
  * a cheap health read runs BETWEEN properties; if the camera stops answering
    the run aborts and goes straight to restore
  * any single write over --watchdog seconds aborts the run
  * originals come from one full tree read, and are restored in DEPENDENCY
    ORDER (program mode first, then the exposure triple, then the rest),
    because changing program mode re-derives aperture and shutter
  * `expprogram` is EXCLUDED here -- it is where the crash happened. Test it
    with --only expprogram in its own process, after this run has restored.
  * every sample is flushed to disk as it is taken, so a crash leaves a trail

    toolbox run -c python python3.11 tools/bench/settings_bench.py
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

# Restore order matters: these go back first, in this order.
RESTORE_FIRST = ["expprogram", "f-number", "shutterspeed", "iso"]

# Properties to exercise. Vendor codes carry the label libgphoto2 printed for
# them in --summary, so the results table is readable.
LABELS = {
    "iso": "ISO", "whitebalance": "White Balance", "f-number": "Aperture",
    "shutterspeed": "Shutter Speed", "focusmode": "Focus Mode",
    "capturemode": "Drive Mode", "imagequality": "File Format (RAW/JPEG)",
    "imagesize": "Image Size", "aspectratio": "Aspect Ratio",
    "exposuremetermode": "Metering Mode", "flashmode": "Flash Mode",
    "expprogram": "Shoot Mode / Exposure Program",
    "d201": "D-Range Optimizer", "d23f": "Picture Profile",
    "d240": "Creative Style", "d241": "Movie File Format",
    "d242": "Movie Recording Setting (video quality)",
    "d235": "Manual Focus Adjust Enabled", "d25f": "Zoom Setting",
    "d247": "unknown 0xd247 (focus-area candidate)",
    "5004": "Compression Setting",
}
DEFAULT_TARGETS = [k for k in LABELS if k != "expprogram"]

# Choices to never select: they change metering behaviour or start multi-shot
# or interval capture rather than just setting a value.
SKIP_CHOICE = ("Auto", "Multi Frame Noise Reduction", "Unknown")


def summarise(xs):
    s = sorted(xs)
    q = lambda p: s[min(len(s) - 1, int(round(p * (len(s) - 1))))]
    return {"n": len(s), "min_ms": round(s[0], 2),
            "median_ms": round(statistics.median(s), 2),
            "p95_ms": round(q(0.95), 2), "max_ms": round(s[-1], 2)}


def pick_pair(widget, current):
    ch = [widget.get_choice(i) for i in range(widget.count_choices())]
    usable = [c for c in ch if c not in (None, "") and
              not any(s in str(c) for s in SKIP_CHOICE)]
    if len(usable) < 2:
        return None
    if current in usable:
        i = usable.index(current)
        return current, usable[(i + 1) % len(usable)]
    return usable[0], usable[1]


def set_value(camera, name, value):
    w = gp.gp_camera_get_single_config(camera, name)[1]
    w.set_value(value)
    gp.gp_camera_set_single_config(camera, name, w)


def healthy(camera):
    """One cheap read. False means stop touching the camera."""
    try:
        gp.gp_camera_get_single_config(camera, "batterylevel")
        return True
    except gp.GPhoto2Error:
        return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-n", type=int, default=8, help="samples per property")
    ap.add_argument("--delay", type=float, default=0.25, help="pause between writes")
    ap.add_argument("--budget", type=int, default=250, help="max total writes")
    ap.add_argument("--watchdog", type=float, default=6.0, help="abort if a write exceeds this")
    ap.add_argument("--only", nargs="*", help="test just these properties")
    args = ap.parse_args()

    targets = args.only if args.only else DEFAULT_TARGETS
    RESULTS.mkdir(exist_ok=True)
    path = RESULTS / f"settings-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"

    camera = gp.Camera()
    camera.init()
    cfg = camera.get_config()

    originals, plan, skipped = {}, {}, {}
    for name in targets:
        try:
            w = cfg.get_child_by_name(name)
        except gp.GPhoto2Error:
            skipped[name] = "absent"; continue
        if w.get_readonly():
            skipped[name] = "read-only"; continue
        cur = w.get_value()
        pair = pick_pair(w, cur)
        if pair is None:
            skipped[name] = "fewer than 2 usable choices"; continue
        originals[name] = cur
        plan[name] = pair

    out = path.open("w")
    out.write(json.dumps({
        "record": "header", "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "transport": "A (USB, PC Remote)", "firmware": "2.01",
        "metric": "set_single_config round trip (command applied)",
        "n": args.n, "delay_s": args.delay, "budget": args.budget,
        "originals": {k: str(v) for k, v in originals.items()},
        "skipped": skipped,
    }) + "\n"); out.flush()
    print(f"skipped: {json.dumps(skipped)}", file=sys.stderr)

    summaries, writes, aborted = [], 0, None
    try:
        for name, (a, b) in plan.items():
            if not healthy(camera):
                aborted = f"camera stopped answering before {name}"; break
            lat, err = [], None
            for i in range(args.n + WARMUP):
                if writes >= args.budget:
                    aborted = "write budget exhausted"; break
                target = a if i % 2 == 0 else b
                t0 = time.perf_counter()
                try:
                    set_value(camera, name, target)
                except gp.GPhoto2Error as e:
                    err = str(e); break
                dt = (time.perf_counter() - t0) * 1000
                writes += 1
                if dt / 1000 > args.watchdog:
                    aborted = f"{name} write took {dt/1000:.1f}s (watchdog)"; break
                if i >= WARMUP:
                    lat.append(dt)
                    out.write(json.dumps({"prop": name, "i": i - WARMUP,
                                          "ms": round(dt, 2), "to": str(target)}) + "\n")
                    out.flush()
                time.sleep(args.delay)
            s = {"record": "summary", "prop": name, "label": LABELS.get(name, name)}
            if err:
                s["error"] = err
            elif lat:
                s.update({"alternated": [str(a), str(b)], **summarise(lat)})
            else:
                s["error"] = "no samples"
            summaries.append(s); out.write(json.dumps(s) + "\n"); out.flush()
            print(f"  {LABELS.get(name, name):42s} "
                  f"{s.get('median_ms', s.get('error'))}", file=sys.stderr)
            if aborted:
                break
    finally:
        if aborted:
            print(f"\nABORTED: {aborted}", file=sys.stderr)
        print("restoring (dependency order)", file=sys.stderr)
        order = ([n for n in RESTORE_FIRST if n in originals] +
                 [n for n in originals if n not in RESTORE_FIRST])
        restored = {}
        for name in order:
            for attempt in range(3):
                try:
                    set_value(camera, name, originals[name])
                    time.sleep(0.35)
                    now = camera.get_config().get_child_by_name(name).get_value()
                    if str(now) == str(originals[name]):
                        restored[name] = "ok"; break
                    restored[name] = f"MISMATCH now={now!r} want={originals[name]!r}"
                except gp.GPhoto2Error as e:
                    restored[name] = f"error: {e}"
                time.sleep(0.4)
        out.write(json.dumps({"record": "restore", "aborted": aborted,
                              "writes": writes, "result": restored}) + "\n")
        out.close()
        bad = {k: v for k, v in restored.items() if v != "ok"}
        print(json.dumps(bad, indent=2) if bad else "all settings restored",
              file=sys.stderr)
        try:
            camera.exit()
        except Exception:
            pass

    print(json.dumps(summaries, indent=2))
    print(f"\nwrites: {writes} | raw: {path}", file=sys.stderr)


if __name__ == "__main__":
    main()
