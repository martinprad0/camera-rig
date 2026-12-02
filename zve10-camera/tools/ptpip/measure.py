#!/usr/bin/env python3
"""Measure one wireless transport, so Access Point and Direct are comparable.

Takes the camera's IP and a label, runs the identical battery either way, and
writes a JSON row per run. Everything here is read-only: the vendor handshake,
property reads and liveview pulls. Nothing is written to the camera.

Numbers to compare against, from transport A over USB:
    liveview 1024x680, 29.96 fps, 9.24 Mbit/s, 33 ms per frame
    full property tree read 430-570 ms
"""

import argparse
import itertools
import json
import os
import statistics
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from client import (OP_CLOSE_SESSION, OP_GET_STORAGE_IDS, OP_OPEN_SESSION, RC_OK,
                    connect_command, connect_event, identity, operation,
                    parse_ext_device_info, sony_handshake)

LIVEVIEW_HANDLE = 0xFFFFC002
OP_GET_OBJECT = 0x1009
OP_GET_ALL_PROPS = 0x9209


def ping_stats(ip, count=20, size=None):
    """RTT and loss, to separate the air from the camera."""
    cmd = ["ping", "-c", str(count), "-i", "0.3", "-q"]
    if size:
        cmd += ["-s", str(size)]
    out = subprocess.run(cmd + [ip], capture_output=True, text=True).stdout
    stats = {"loss_pct": None, "rtt_min": None, "rtt_avg": None, "rtt_max": None}
    for line in out.splitlines():
        if "packet loss" in line:
            for part in line.split(","):
                if "packet loss" in part:
                    stats["loss_pct"] = float(part.strip().split("%")[0])
        if line.startswith("rtt"):
            nums = line.split("=")[1].split("ms")[0].strip().split("/")
            stats["rtt_min"], stats["rtt_avg"], stats["rtt_max"] = (
                float(nums[0]), float(nums[1]), float(nums[2]))
    return stats


def link_info():
    """Signal and rate for the association we are measuring over."""
    out = subprocess.run(["iw", "dev", "wlo1", "link"], capture_output=True,
                         text=True).stdout
    info = {}
    for line in out.splitlines():
        line = line.strip()
        for key, field in (("SSID:", "ssid"), ("freq:", "freq_mhz"),
                           ("signal:", "signal_dbm"), ("tx bitrate:", "tx_bitrate"),
                           ("rx bitrate:", "rx_bitrate")):
            if line.startswith(key):
                info[field] = line[len(key):].strip()
    return info


def main():
    p = argparse.ArgumentParser(description=__doc__,
                               formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("ip")
    p.add_argument("--label", required=True, help="e.g. wifi-direct, wifi-ap")
    p.add_argument("--frames", type=int, default=40)
    p.add_argument("--timeout", type=float, default=25.0)
    args = p.parse_args()

    run = {"label": args.label, "ip": args.ip,
           "when": time.strftime("%Y-%m-%dT%H:%M:%S"), "link": link_info()}
    print(f"=== {args.label} @ {args.ip} ===")
    for k, v in run["link"].items():
        print(f"  {k:12s} {v}")

    print("\n  --- ICMP ---")
    run["ping_small"] = ping_stats(args.ip, 20)
    run["ping_1400"] = ping_stats(args.ip, 15, size=1400)
    for name in ("ping_small", "ping_1400"):
        s = run[name]
        print(f"  {name:11s} avg {s['rtt_avg']} ms  min {s['rtt_min']}  "
              f"max {s['rtt_max']}  loss {s['loss_pct']}%")

    counter = itertools.count(1)
    guid, name, _ = identity()
    print("\n  --- handshake ---")
    t0 = time.perf_counter()
    sock, conn = connect_command(args.ip, guid, name, args.timeout)
    run["init_ms"] = (time.perf_counter() - t0) * 1000
    evt = connect_event(args.ip, conn, args.timeout)
    try:
        operation(sock, OP_OPEN_SESSION, params=(1,), txn=0)
        t0 = time.perf_counter()
        ext = parse_ext_device_info(sony_handshake(sock, counter))
        run["sony_handshake_ms"] = (time.perf_counter() - t0) * 1000
        run["property_codes"] = sum(len(a) for a in ext.get("arrays", []))
        print(f"  init {run['init_ms']:.1f} ms, vendor handshake "
              f"{run['sony_handshake_ms']:.1f} ms, {run['property_codes']} codes")

        _, code, _ = operation(sock, OP_GET_STORAGE_IDS, txn=next(counter))
        run["storage_rc"] = f"0x{code:04x}"
        print(f"  GetStorageIDs -> 0x{code:04x}"
              f"{'  (StoreNotAvailable)' if code == 0x2013 else ''}")

        print("\n  --- property tree ---")
        lat = []
        for _ in range(10):
            t0 = time.perf_counter()
            operation(sock, OP_GET_ALL_PROPS, params=(0xC8,), txn=next(counter))
            lat.append((time.perf_counter() - t0) * 1000)
        run["proptree_ms_median"] = statistics.median(lat)
        run["proptree_ms_min"] = min(lat)
        print(f"  full read: median {statistics.median(lat):.1f} ms, "
              f"min {min(lat):.1f} ms   (USB 430-570 ms)")

        print(f"\n  --- liveview, {args.frames} frames ---")
        for _ in range(3):      # warm up
            operation(sock, OP_GET_OBJECT, params=(LIVEVIEW_HANDLE,), txn=next(counter))
        sizes, gaps = [], []
        prev = t_start = time.perf_counter()
        for i in range(args.frames):
            blob, code, _ = operation(sock, OP_GET_OBJECT, params=(LIVEVIEW_HANDLE,),
                                      txn=next(counter))
            now = time.perf_counter()
            if code != RC_OK:
                print(f"    frame {i}: rc 0x{code:04x}")
                continue
            sizes.append(len(blob))
            gaps.append((now - prev) * 1000)
            prev = now
        total = time.perf_counter() - t_start
        run["frames"] = len(sizes)
        run["seconds"] = total
        run["fps"] = len(sizes) / total if total else 0
        run["mbit_s"] = sum(sizes) * 8 / total / 1e6 if total else 0
        run["frame_kib_mean"] = statistics.mean(sizes) / 1024 if sizes else 0
        run["frame_ms_median"] = statistics.median(gaps) if gaps else 0
        run["frame_ms_min"] = min(gaps) if gaps else 0
        run["frame_ms_max"] = max(gaps) if gaps else 0
        print(f"  {run['frames']} frames in {total:.2f} s")
        print(f"  fps        {run['fps']:.2f}        (USB 29.96)")
        print(f"  throughput {run['mbit_s']:.2f} Mbit/s   (USB 9.24)")
        print(f"  frame      {run['frame_kib_mean']:.1f} KiB, median "
              f"{run['frame_ms_median']:.1f} ms, "
              f"{run['frame_ms_min']:.1f}-{run['frame_ms_max']:.1f}")

        if sizes:
            blob, code, _ = operation(sock, OP_GET_OBJECT, params=(LIVEVIEW_HANDLE,),
                                      txn=next(counter))
            j = blob.find(b"\xff\xd8")
            if j >= 0:
                os.makedirs("results/frames", exist_ok=True)
                out = f"results/frames/{args.label}-liveview-{time.strftime('%H%M%S')}.jpg"
                with open(out, "wb") as fh:
                    fh.write(blob[j:])
                run["frame_file"] = out
                print(f"  proof frame {out}")
        operation(sock, OP_CLOSE_SESSION, txn=next(counter))
    finally:
        evt.close()
        sock.close()

    os.makedirs("results", exist_ok=True)
    out = f"results/ptpip-measure-{args.label}-{time.strftime('%Y%m%d-%H%M%S')}.json"
    with open(out, "w") as fh:
        json.dump(run, fh, indent=2)
    print(f"\n  written {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
