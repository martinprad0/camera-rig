#!/usr/bin/env python3.11
"""Measure the USB PTP control channel on a Sony ZV-E10.

Runs inside the `python` toolbox on python3.11:

    toolbox run -c python python3.11 tools/bench/ptp_bench.py liveview -n 300
    toolbox run -c python python3.11 tools/bench/ptp_bench.py propread -n 300

Everything opens ONE PTP session and loops inside it — per-iteration connect
would swamp the measurement with setup cost. Raw samples go to
results/<mode>-<stamp>.jsonl, one object per iteration after a header object,
so distributions can be recomputed later without the camera present.

Read-only by default. `propwrite` changes a camera setting and is therefore
opt-in via --i-will-change-a-setting; it restores the original value on exit.
"""

import argparse
import json
import platform
import statistics
import subprocess
import sys
import time
from pathlib import Path

import gphoto2 as gp

ROOT = Path(__file__).resolve().parents[2]
RESULTS = ROOT / "results"

WARMUP = 5          # discarded: session setup and pipeline spin-up are a
                    # different measurement, not part of steady-state latency


def sh(*cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True).stdout.strip()
    except Exception:
        return ""


def env_header(camera, mode, n):
    """Everything needed to make this run comparable to another one."""
    props = {}
    try:
        for name in ("deviceversion", "cameramodel", "serialnumber", "batterylevel"):
            try:
                props[name] = gp.gp_camera_get_single_config(camera, name)[1].get_value()
            except gp.GPhoto2Error:
                pass
    except Exception:
        pass
    return {
        "record": "header",
        "mode": mode,
        "n": n,
        "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "transport": "A (USB, PC Remote)",
        "camera": props,
        "firmware": props.get("deviceversion"),
        "libgphoto2": gp.gp_library_version(gp.GP_VERSION_SHORT)[0],
        "python_gphoto2": gp.__version__,
        "python": platform.python_version(),
        "kernel": platform.release(),
        "usb": sh("lsusb", "-d", "054c:0d97"),
        "warmup_discarded": WARMUP,
    }


def summarise(samples_ms):
    """Distributions, not averages -- a mean hides exactly the stalls we want."""
    s = sorted(samples_ms)
    q = lambda p: s[min(len(s) - 1, int(round(p * (len(s) - 1))))]
    return {
        "n": len(s),
        "min_ms": round(s[0], 3),
        "median_ms": round(statistics.median(s), 3),
        "p95_ms": round(q(0.95), 3),
        "max_ms": round(s[-1], 3),
        "stdev_ms": round(statistics.stdev(s), 3) if len(s) > 1 else 0.0,
    }


def run_liveview(camera, n, out):
    """Sustained liveview: per-frame latency, delivered fps, bytes/second."""
    sizes, lat = [], []
    t_start = time.perf_counter()
    for i in range(n + WARMUP):
        t0 = time.perf_counter()
        cf = camera.capture_preview()
        data = memoryview(cf.get_data_and_size())
        dt = (time.perf_counter() - t0) * 1000
        if i >= WARMUP:
            lat.append(dt)
            sizes.append(len(data))
            out.write(json.dumps({"i": i - WARMUP, "ms": round(dt, 3),
                                  "bytes": len(data)}) + "\n")
    wall = time.perf_counter() - t_start
    return lat, {
        "frame_bytes_median": int(statistics.median(sizes)),
        "fps_delivered": round(len(lat) / wall, 2),
        "bytes_per_s": int(sum(sizes) / wall),
        "mbit_per_s": round(sum(sizes) * 8 / wall / 1e6, 2),
    }


def run_propread(camera, n, out, prop):
    """WARNING: this measures libgphoto2's property CACHE, not the camera.

    Measured at ~12 microseconds median, two orders of magnitude below a USB 2.0
    round trip. Kept only to demonstrate the trap. For real instruction latency
    use tools/bench/raw_ptp.py, which puts a PTP container on the wire and
    measures ~2 ms median.
    """
    print("NOTE: propread times libgphoto2's cache, not the wire. "
          "Use raw_ptp.py for instruction latency.", file=sys.stderr)
    lat = []
    for i in range(n + WARMUP):
        t0 = time.perf_counter()
        gp.gp_camera_get_single_config(camera, prop)
        dt = (time.perf_counter() - t0) * 1000
        if i >= WARMUP:
            lat.append(dt)
            out.write(json.dumps({"i": i - WARMUP, "ms": round(dt, 3)}) + "\n")
    return lat, {"prop": prop}


def run_propwrite(camera, n, out, prop):
    """Set a property and time until the camera reports the new value back.

    Includes the camera actually applying the change, which is the honest
    thing to measure -- an ack alone would understate it.
    """
    widget = gp.gp_camera_get_single_config(camera, prop)[1]
    original = widget.get_value()
    choices = [widget.get_choice(i) for i in range(widget.count_choices())]
    choices = [c for c in choices if c and c != "16777215"]   # 16777215 = ISO AUTO
    if len(choices) < 2:
        raise SystemExit(f"{prop!r} has too few choices to alternate between")
    a, b = choices[len(choices) // 2], choices[len(choices) // 2 + 1]

    lat = []
    try:
        for i in range(n + WARMUP):
            target = a if i % 2 == 0 else b
            t0 = time.perf_counter()
            w = gp.gp_camera_get_single_config(camera, prop)[1]
            w.set_value(target)
            gp.gp_camera_set_single_config(camera, prop, w)
            # Poll until the camera echoes the new value -- that is when the
            # change is real, not merely accepted.
            while gp.gp_camera_get_single_config(camera, prop)[1].get_value() != target:
                pass
            dt = (time.perf_counter() - t0) * 1000
            if i >= WARMUP:
                lat.append(dt)
                out.write(json.dumps({"i": i - WARMUP, "ms": round(dt, 3),
                                      "to": target}) + "\n")
    finally:
        try:
            w = gp.gp_camera_get_single_config(camera, prop)[1]
            w.set_value(original)
            gp.gp_camera_set_single_config(camera, prop, w)
            print(f"restored {prop} = {original}", file=sys.stderr)
        except gp.GPhoto2Error as e:
            print(f"WARNING: could not restore {prop}: {e}", file=sys.stderr)
    return lat, {"prop": prop, "alternated": [a, b]}


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", choices=["liveview", "propread", "propwrite"])
    ap.add_argument("-n", type=int, default=200, help="samples after warmup")
    ap.add_argument("--prop", default="iso", help="config name for prop modes")
    ap.add_argument("--i-will-change-a-setting", action="store_true",
                    help="required for propwrite; it alters the camera")
    args = ap.parse_args()

    if args.mode == "propwrite" and not args.i_will_change_a_setting:
        raise SystemExit("propwrite alters a camera setting -- pass "
                         "--i-will-change-a-setting to allow it")

    RESULTS.mkdir(exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    path = RESULTS / f"{args.mode}-{stamp}.jsonl"

    camera = gp.Camera()
    camera.init()
    try:
        with path.open("w") as out:
            header = env_header(camera, args.mode, args.n)
            out.write(json.dumps(header) + "\n")
            print(f"firmware {header['firmware']} | libgphoto2 "
                  f"{header['libgphoto2']} | n={args.n} (+{WARMUP} discarded)",
                  file=sys.stderr)

            if args.mode == "liveview":
                lat, extra = run_liveview(camera, args.n, out)
            elif args.mode == "propread":
                lat, extra = run_propread(camera, args.n, out, args.prop)
            else:
                lat, extra = run_propwrite(camera, args.n, out, args.prop)

            summary = {"record": "summary", **summarise(lat), **extra}
            out.write(json.dumps(summary) + "\n")
    finally:
        camera.exit()

    print(json.dumps(summary, indent=2))
    print(f"\nraw samples: {path}", file=sys.stderr)


if __name__ == "__main__":
    main()
