#!/usr/bin/env python3.11
"""Separate command ACCEPTANCE from command EFFECT.

Everything measured so far timed how long `set_single_config` takes to return:
20-60 ms for most properties. That is the camera acknowledging the PTP
SetDevicePropValue, and it is NOT the setting being live. Writing expprogram=A
and reading the value straight back returns the OLD value; the new one appears
several hundred milliseconds later.

So each property has two latencies, and a remote-control app needs both:

  accept_ms   the SetDevicePropValue round trip -- when you may send the next
              command without overrunning the body
  settle_ms   until the camera reports the new value -- when the setting is
              actually in effect and a frame shot now would use it

settle is measured by pumping the PTP event queue (`wait_for_event`), which is
how the driver learns about property changes, and reading back until the value
matches. Events are counted too, because an event-driven client should not poll
at all -- it should wait on exactly these.

    toolbox run -c python python3.11 tools/bench/settle_bench.py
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
POLL_MS = 40
SETTLE_TIMEOUT = 4.0

EVENT_NAMES = {
    gp.GP_EVENT_UNKNOWN: "UNKNOWN", gp.GP_EVENT_TIMEOUT: "TIMEOUT",
    gp.GP_EVENT_FILE_ADDED: "FILE_ADDED",
    gp.GP_EVENT_FOLDER_ADDED: "FOLDER_ADDED",
    gp.GP_EVENT_CAPTURE_COMPLETE: "CAPTURE_COMPLETE",
    gp.GP_EVENT_FILE_CHANGED: "FILE_CHANGED",
}

# (name, label, value_a, value_b) -- same inert pairs as the sweep.
TARGETS = [
    ("iso",                "ISO",                      "2000", "1600"),
    ("shutterspeed",       "Shutter Speed",            "1/250", "1/200"),
    ("f-number",           "Aperture",                 "f/1.7", "f/2"),
    ("whitebalance",       "White Balance",            "Automatic", "Cloudy"),
    ("imagequality",       "File Format (RAW/JPEG)",   "RAW", "RAW+JPEG"),
    ("focusarea",          "Focus Area",               "Wide", "Zone"),
    ("dro",                "DRO",                      "DRO Auto", "DRO Lv1"),
    ("exposuremetermode",  "Metering Mode",            "Multi", "Center"),
    ("aspectratio",        "Aspect Ratio",             "3:2", "16:9"),
    ("focusmode",          "Focus Mode",               "Manual", "AF-A"),
    ("expprogram",         "Shoot Mode (stills only)", "M", "A"),
]


def summarise(xs):
    s = sorted(x for x in xs if x is not None)
    if not s:
        return {"n": 0}
    q = lambda p: s[min(len(s) - 1, int(round(p * (len(s) - 1))))]
    return {"n": len(s), "min_ms": round(s[0], 1),
            "median_ms": round(statistics.median(s), 1),
            "p95_ms": round(q(0.95), 1), "max_ms": round(s[-1], 1)}


def put(camera, name, value):
    w = gp.gp_camera_get_single_config(camera, name)[1]
    t = w.get_type()
    w.set_value(float(value) if t == gp.GP_WIDGET_RANGE else
                int(float(value)) if t == gp.GP_WIDGET_TOGGLE else str(value))
    gp.gp_camera_set_single_config(camera, name, w)


def wait_until_visible(camera, name, want):
    """Pump events and re-read until the body reports `want`. Returns (ms, events)."""
    t0 = time.perf_counter()
    events = []
    while (time.perf_counter() - t0) < SETTLE_TIMEOUT:
        etype, _data = camera.wait_for_event(POLL_MS)
        if etype != gp.GP_EVENT_TIMEOUT:
            events.append(EVENT_NAMES.get(etype, str(etype)))
        try:
            now = str(gp.gp_camera_get_single_config(camera, name)[1].get_value())
        except gp.GPhoto2Error:
            continue
        if now == str(want):
            return (time.perf_counter() - t0) * 1000, events
    return None, events


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-n", type=int, default=5)
    ap.add_argument("--delay", type=float, default=0.4)
    ap.add_argument("--only", nargs="*")
    args = ap.parse_args()

    plan = [t for t in TARGETS if not args.only or t[0] in args.only]
    RESULTS.mkdir(exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    path = RESULTS / f"settle-{stamp}.jsonl"

    camera = gp.Camera()
    camera.init()
    cfg = camera.get_config()
    originals, usable, skipped = {}, [], {}
    for name, label, a, b in plan:
        try:
            w = cfg.get_child_by_name(name)
        except gp.GPhoto2Error:
            skipped[name] = "absent"; continue
        if w.get_readonly():
            skipped[name] = "read-only now"; continue
        originals[name] = str(w.get_value())
        usable.append((name, label, a, b))

    header = {"record": "header",
              "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
              "transport": "A (USB, PC Remote)", "firmware": "2.01",
              "libgphoto2": gp.gp_library_version(gp.GP_VERSION_SHORT)[0],
              "metric": "accept_ms = SetDevicePropValue round trip; "
                        "settle_ms = until the body reports the new value",
              "poll_ms": POLL_MS, "n": args.n,
              "originals": originals, "skipped": skipped}
    (RESULTS / f"settle-{stamp}.originals.json").write_text(json.dumps(header, indent=1))
    out = path.open("w")
    out.write(json.dumps(header) + "\n"); out.flush()

    print(f"{'property':28} {'accept ms':>10} {'settle ms':>10}  events", file=sys.stderr)
    try:
        for name, label, a, b in usable:
            acc, set_, evs, timeouts = [], [], [], 0
            for i in range(args.n + WARMUP):
                target = a if i % 2 == 0 else b
                t0 = time.perf_counter()
                try:
                    put(camera, name, target)
                except gp.GPhoto2Error as e:
                    print(f"  {label}: {e}", file=sys.stderr); break
                accept = (time.perf_counter() - t0) * 1000
                vis, events = wait_until_visible(camera, name, target)
                if vis is None:
                    timeouts += 1
                if i >= WARMUP:
                    acc.append(accept); set_.append(vis); evs += events
                    out.write(json.dumps({"prop": name, "i": i - WARMUP,
                                          "to": target,
                                          "accept_ms": round(accept, 1),
                                          "settle_ms": round(vis, 1) if vis else None,
                                          "events": events}) + "\n")
                    out.flush()
                time.sleep(args.delay)
            s = {"record": "summary", "prop": name, "label": label,
                 "alternated": [a, b],
                 "accept": summarise(acc), "settle": summarise(set_),
                 "settle_timeouts": timeouts,
                 "events_seen": sorted(set(evs))}
            out.write(json.dumps(s) + "\n"); out.flush()
            print(f"{label:28.28} {s['accept'].get('median_ms'):>10} "
                  f"{s['settle'].get('median_ms', '-'):>10}"
                  f"  {','.join(s['events_seen']) or '-'}"
                  f"{f'  ({timeouts} never settled)' if timeouts else ''}",
                  file=sys.stderr)
    finally:
        out.write(json.dumps({"record": "end"}) + "\n")
        out.close()
        print(f"\n-> {path}\nRESTORE: toolbox run -c python python3.11 "
              f"tools/restore_run.py {path.name}", file=sys.stderr)


if __name__ == "__main__":
    main()
