#!/usr/bin/env python3.11
"""Liveview throughput at each Live View Image Quality setting (0xd26a).

The liveview stream is the ONLY way an image gets from a ZV-E10 to the PC over
PC Remote -- captured frames go to the card and the card is not exposed -- so its
ceiling is the ceiling for image transfer on this transport. 0xd26a picks between
two internal qualities, and the question is whether that moves the ceiling or
just the file size.

Read-only apart from one write to 0xd26a, which is restored at the end.

    toolbox run -c python python3.11 tools/bench/liveview_quality.py -n 120
"""

import argparse
import io
import json
import statistics
import sys
import time
from pathlib import Path

import gphoto2 as gp

ROOT = Path(__file__).resolve().parents[2]
RESULTS = ROOT / "results"
WARMUP = 5


def put(camera, name, value):
    w = gp.gp_camera_get_single_config(camera, name)[1]
    w.set_value(str(value))
    gp.gp_camera_set_single_config(camera, name, w)


def get(camera, name):
    return str(gp.gp_camera_get_single_config(camera, name)[1].get_value())


def settle(camera, name, want, timeout=5.0):
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < timeout:
        camera.wait_for_event(120)
        if get(camera, name) == str(want):
            return True
    return False


def dimensions(data):
    """JPEG frame size, without decoding the whole image."""
    try:
        from PIL import Image
        return Image.open(io.BytesIO(data)).size
    except Exception:
        return None


def measure(camera, n, out, label):
    lat, sizes, dims = [], [], None
    for i in range(n + WARMUP):
        t0 = time.perf_counter()
        try:
            cf = camera.capture_preview()
            data = bytes(cf.get_data_and_size())
        except gp.GPhoto2Error as e:
            out({"label": label, "i": i, "error": str(e)}); break
        dt = (time.perf_counter() - t0) * 1000
        if i == WARMUP:
            dims = dimensions(data)
        if i >= WARMUP:
            lat.append(dt); sizes.append(len(data))
            out({"label": label, "i": i - WARMUP, "ms": round(dt, 2),
                 "bytes": len(data)})
    if not lat:
        return {"label": label, "error": "no frames"}
    s = sorted(lat)
    q = lambda p: s[min(len(s) - 1, int(round(p * (len(s) - 1))))]
    med_ms = statistics.median(s)
    med_b = statistics.median(sizes)
    return {"record": "summary", "label": label, "frames": len(lat),
            "resolution": dims,
            "frame_ms": {"min": round(s[0], 2), "median": round(med_ms, 2),
                         "p95": round(q(0.95), 2), "max": round(s[-1], 2)},
            "frame_bytes": {"min": min(sizes), "median": med_b, "max": max(sizes)},
            "fps": round(1000 / med_ms, 2),
            "Mbit_s": round(med_b * 8 * (1000 / med_ms) / 1e6, 2),
            "pct_of_usb2": round(med_b * 8 * (1000 / med_ms) / 480e6 * 100, 2)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-n", type=int, default=120)
    args = ap.parse_args()
    RESULTS.mkdir(exist_ok=True)
    path = RESULTS / f"liveview-quality-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"

    camera = gp.Camera(); camera.init()
    fh = path.open("w")
    def out(rec):
        fh.write(json.dumps(rec) + "\n"); fh.flush()

    original = get(camera, "d26a")
    put(camera, "d26a", original); time.sleep(0.6)   # burn the dropped first write
    out({"record": "header", "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
         "libgphoto2": gp.gp_library_version(gp.GP_VERSION_SHORT)[0],
         "property": "0xd26a Live View Image Quality", "original": original,
         "n": args.n, "warmup_discarded": WARMUP})
    summaries = []
    try:
        for val in ("2", "1"):
            if not settle(camera, "d26a", val):
                if get(camera, "d26a") != val:
                    summaries.append({"label": f"d26a={val}", "error": "would not set"})
                    continue
            s = measure(camera, args.n, out, f"d26a={val}")
            summaries.append(s); out(s)
            print(json.dumps({k: s.get(k) for k in
                              ("label", "resolution", "fps", "Mbit_s",
                               "pct_of_usb2", "frame_bytes")}), file=sys.stderr)
            put(camera, "d26a", "1" if val == "2" else "2")
    finally:
        for _ in range(3):
            try:
                put(camera, "d26a", original)
                if settle(camera, "d26a", original, 3.0):
                    break
            except gp.GPhoto2Error:
                time.sleep(0.4)
        out({"record": "end", "d26a_restored_to": get(camera, "d26a")})
        fh.close()
        camera.exit()
    print(f"\n-> {path}", file=sys.stderr)


if __name__ == "__main__":
    main()
