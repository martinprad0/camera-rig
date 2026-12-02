#!/usr/bin/env python3.11
"""Time shoot-mode transitions (Picture / Video / S&Q) on the ZV-E10.

Kept separate from settings_bench.py because `expprogram` is the property that
crashed libgphoto2 and froze the camera on the first attempt. Precautions:
  * each transition pair runs in its OWN child process, so a segfault costs one
    pair rather than the run
  * generous pacing, few samples
  * expprogram is returned to its original value after every pair

Alternating two arbitrary values would waste the measurement. What costs time on
this body is crossing a CATEGORY boundary -- stills to movie, movie to S&Q -- so
the pairs are chosen to isolate those.

    toolbox run -c python python3.11 tools/bench/shootmode_bench.py
"""

import json
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RESULTS = ROOT / "results"

PAIRS = [
    ("within stills",      "M",                      "A"),
    ("stills -> movie",    "M",                      "Movie (M)"),
    ("movie -> S&Q",       "Movie (M)",              "Movie S&Q Motion (M)"),
    ("stills -> S&Q",      "M",                      "Movie S&Q Motion (M)"),
]

CHILD = r'''
import sys, json, time, gphoto2 as gp
a, b, n, delay = sys.argv[1], sys.argv[2], int(sys.argv[3]), float(sys.argv[4])
c = gp.Camera(); c.init()
lat = []
try:
    for i in range(n + 1):                      # first is warmup
        target = a if i % 2 == 0 else b
        t0 = time.perf_counter()
        w = gp.gp_camera_get_single_config(c, "expprogram")[1]
        w.set_value(target)
        gp.gp_camera_set_single_config(c, "expprogram", w)
        dt = (time.perf_counter() - t0) * 1000
        if i >= 1:
            lat.append({"ms": round(dt, 2), "to": target})
        time.sleep(delay)
    print(json.dumps(lat))
finally:
    try: c.exit()
    except Exception: pass
'''

RESTORE = r'''
import sys, time, gphoto2 as gp
c = gp.Camera(); c.init()
try:
    for _ in range(3):
        w = gp.gp_camera_get_single_config(c, "expprogram")[1]
        w.set_value(sys.argv[1])
        gp.gp_camera_set_single_config(c, "expprogram", w)
        time.sleep(0.5)
        if str(c.get_config().get_child_by_name("expprogram").get_value()) == sys.argv[1]:
            print("ok"); break
        time.sleep(0.5)
finally:
    try: c.exit()
    except Exception: pass
'''


def run(code, *args, timeout=120):
    return subprocess.run(["python3.11", "-c", code, *map(str, args)],
                          capture_output=True, text=True, timeout=timeout)


def summarise(xs):
    s = sorted(xs)
    q = lambda p: s[min(len(s) - 1, int(round(p * (len(s) - 1))))]
    return {"n": len(s), "min_ms": round(s[0], 2),
            "median_ms": round(statistics.median(s), 2),
            "p95_ms": round(q(0.95), 2), "max_ms": round(s[-1], 2)}


def main():
    RESULTS.mkdir(exist_ok=True)
    path = RESULTS / f"shootmode-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"
    original = "M"
    n, delay = 6, 0.6

    summaries = []
    with path.open("w") as out:
        out.write(json.dumps({"record": "header", "transport": "A (USB, PC Remote)",
                              "firmware": "2.01", "n": n, "delay_s": delay,
                              "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                              "original_expprogram": original}) + "\n")
        for label, a, b in PAIRS:
            p = run(CHILD, a, b, n, delay)
            try:
                samples = json.loads((p.stdout or "").strip().splitlines()[-1])
            except Exception:
                s = {"record": "summary", "pair": label,
                     "error": f"child failed (exit {p.returncode}) "
                              f"{(p.stderr or '').strip()[-160:]}"}
                summaries.append(s); out.write(json.dumps(s) + "\n")
                print(f"  {label:18s} FAILED", file=sys.stderr)
            else:
                for i, rec in enumerate(samples):
                    out.write(json.dumps({"pair": label, "i": i, **rec}) + "\n")
                s = {"record": "summary", "pair": label, "between": [a, b],
                     **summarise([r["ms"] for r in samples])}
                summaries.append(s); out.write(json.dumps(s) + "\n")
                print(f"  {label:18s} median {s['median_ms']:8.2f} ms", file=sys.stderr)
            out.flush()
            r = run(RESTORE, original)
            print(f"    restore -> {(r.stdout or '').strip() or 'FAILED'}", file=sys.stderr)
            time.sleep(0.5)

    print(json.dumps(summaries, indent=2))
    print(f"\nraw: {path}", file=sys.stderr)


if __name__ == "__main__":
    main()
