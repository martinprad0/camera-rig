#!/usr/bin/env python3.11
"""Optical power zoom on the kit lens: what unlocks, how it drives, how fast.

The 25 mm prime could only do Clear Image / Digital Zoom -- a sensor crop, gated
behind File Format = JPEG. A power-zoom lens should additionally expose the real
thing. Questions this answers:

  * does `d2dd` Zoom Operation stop being a degenerate 0..0 range, and is it a
    DIRECTION control (drive until told to stop) rather than a position?
  * does `focalposition` / `d24c` track the lens through its travel?
  * how long does a full 16 -> 50 mm sweep take when driven over USB?
  * does the variable maximum aperture (f/3.5 wide, f/5.6 tele) show up as the
    f-number choice list changing mid-sweep? That is a kit-lens exclusive.
  * does `d25c` Zoom Scale now stack crop zoom on top of optical?

`d260` Zoom Type Status is the lens-detection signal: 1 with the prime, 4 with
the power-zoom kit lens.

SAFETY. Writing a RANGE widget whose range is 0..0 segfaults libgphoto2 (0xd2dc
and 0xd2d1 both did), so every write here is guarded on a non-degenerate range.
Zoom Operation is a latch if it is a direction control, so it is returned to 0 in
a `finally` -- otherwise the lens keeps travelling after this process exits.

    toolbox run -c python python3.11 tools/bench/zoom_optical.py
"""

import argparse
import json
import time
from pathlib import Path

import gphoto2 as gp

ROOT = Path(__file__).resolve().parents[2]
RESULTS = ROOT / "results"

SURFACE = ["d25b", "d25f", "d25c", "d25d", "d260", "d2dd", "zoom", "d214",
           "focalposition", "d24c", "d279", "d27a"]
# Read for the baseline snapshot, so the body can be put back afterwards.
BASELINE = ["expprogram", "imagequality", "focusmode", "capturemode", "f-number",
            "shutterspeed", "iso", "whitebalance", "d25f", "d25c"]


def read(c, n):
    try:
        return str(gp.gp_camera_get_single_config(c, n)[1].get_value())
    except gp.GPhoto2Error as e:
        return f"<{e}>"


def put(c, n, v):
    w = gp.gp_camera_get_single_config(c, n)[1]
    t = w.get_type()
    w.set_value(float(v) if t == gp.GP_WIDGET_RANGE else
                int(float(v)) if t == gp.GP_WIDGET_TOGGLE else str(v))
    gp.gp_camera_set_single_config(c, n, w)


def settle(c, n, want, sec=8.0):
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < sec:
        c.wait_for_event(150)
        if read(c, n) == str(want):
            return round((time.perf_counter() - t0) * 1000, 1)
    return None


def shape(cfg, name):
    """One node, off an already-fetched tree. Never refetch per node: eight
    back-to-back get_config() calls segfault the driver."""
    try:
        w = cfg.get_child_by_name(name)
    except gp.GPhoto2Error as e:
        return {"present": False, "why": str(e)}
    d = {"readonly": bool(w.get_readonly()), "value": str(w.get_value())}
    t = w.get_type()
    if t == gp.GP_WIDGET_RANGE:
        lo, hi, st = w.get_range()
        d["range"] = [lo, hi, st]
        d["degenerate"] = (lo == hi == 0.0)
    elif t in (gp.GP_WIDGET_RADIO, gp.GP_WIDGET_MENU):
        d["choices"] = [w.get_choice(i) for i in range(w.count_choices())]
    return d


def surface(c):
    cfg = c.get_config()
    return {n: shape(cfg, n) for n in SURFACE}


def aperture_list(c):
    w = c.get_config().get_child_by_name("f-number")
    return [w.get_choice(i) for i in range(w.count_choices())], str(w.get_value())


def sweep(c, node, target, out, label, seconds=8.0, hz=8):
    """Drive `node` to `target` and watch the lens move.

    Samples focal position, zoom scale, the zoom bar and the aperture while the
    lens travels, so a direction-style control shows up as a moving position and
    a position-style control as a single jump.
    """
    t0 = time.perf_counter()
    try:
        put(c, node, target)
    except gp.GPhoto2Error as e:
        out({"sweep": label, "error": str(e)})
        return
    call_ms = (time.perf_counter() - t0) * 1000
    samples, last = [], None
    while time.perf_counter() - t0 < seconds:
        fp = read(c, "focalposition")
        rec = {"ms": round((time.perf_counter() - t0) * 1000, 1), "focalposition": fp,
               "d24c": read(c, "d24c"), "zoom_scale": read(c, "d25c"),
               "bar": read(c, "d25d"), "f": read(c, "f-number")}
        if rec != last:
            samples.append(rec)
            last = dict(rec, ms=rec["ms"])
        time.sleep(1.0 / hz)
    moved = {s["focalposition"] for s in samples}
    out({"sweep": label, "node": node, "to": target,
         "call_ms": round(call_ms, 1),
         "focalposition_values": sorted(moved),
         "moved": len(moved) > 1,
         "aperture_values": sorted({s["f"] for s in samples}),
         "samples": samples})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", default="as-is",
                    help="'as-is', 'movie', or 'stills-jpeg'")
    args = ap.parse_args()
    RESULTS.mkdir(exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    path = RESULTS / f"zoom-optical-{args.state}-{stamp}.jsonl"

    c = gp.Camera(); c.init()
    fh = path.open("w")

    def out(rec):
        fh.write(json.dumps(rec) + "\n"); fh.flush()
        trimmed = {k: v for k, v in rec.items() if k != "samples"}
        print(json.dumps(trimmed)[:700])

    # Spend the silently-discarded first write on a no-op.
    try:
        put(c, "whitebalance", read(c, "whitebalance")); time.sleep(0.8)
    except gp.GPhoto2Error:
        pass

    baseline = {n: read(c, n) for n in BASELINE}
    (RESULTS / f"baseline-kitlens-{stamp}.json").write_text(
        json.dumps(baseline, indent=1))
    aps, apnow = aperture_list(c)
    out({"record": "header", "state": args.state, "utc": stamp,
         "libgphoto2": gp.gp_library_version(gp.GP_VERSION_SHORT)[0],
         "baseline": baseline, "aperture_choices": aps, "aperture_now": apnow,
         "zoom_type_d260": read(c, "d260")})

    try:
        if args.state == "movie":
            put(c, "expprogram", "Movie (M)")
            out({"gate": "expprogram=Movie (M)",
                 "settle_ms": settle(c, "expprogram", "Movie (M)")})
        elif args.state == "stills-jpeg":
            put(c, "expprogram", "M")
            out({"gate": "expprogram=M", "settle_ms": settle(c, "expprogram", "M")})
            time.sleep(1.0)
            put(c, "imagequality", "JPEG")
            out({"gate": "imagequality=JPEG",
                 "settle_ms": settle(c, "imagequality", "JPEG")})
        time.sleep(1.5)

        surf = surface(c)
        out({"record": "zoom_surface", "surface": surf})

        # --- optical zoom: Zoom Operation (0xd2dd) ---
        op = surf.get("d2dd", {})
        if op.get("readonly") is False and op.get("degenerate") is False:
            lo, hi, st = op["range"]
            out({"note": f"Zoom Operation is live: range {lo}..{hi} step {st}"})
            try:
                sweep(c, "d2dd", hi, out, "optical tele (d2dd max)")
                put(c, "d2dd", 0.0); time.sleep(1.0)
                sweep(c, "d2dd", lo, out, "optical wide (d2dd min)")
            finally:
                try:
                    put(c, "d2dd", 0.0)      # latch: never leave it driving
                except gp.GPhoto2Error:
                    pass
        else:
            out({"note": "Zoom Operation still read-only or degenerate",
                 "d2dd": op})

        # --- crop zoom on top: Zoom Scale (0xd25c) ---
        sc = surf.get("d25c", {})
        if sc.get("readonly") is False and sc.get("degenerate") is False:
            lo, hi, st = sc["range"]
            out({"note": f"Zoom Scale is live: {lo/1000:.1f}x..{hi/1000:.1f}x"})
            for target in (lo, (lo + hi) / 2, hi, lo):
                t0 = time.perf_counter()
                try:
                    put(c, "d25c", float(target))
                except gp.GPhoto2Error as e:
                    out({"zoom_scale": target, "error": str(e)}); continue
                call = (time.perf_counter() - t0) * 1000
                ms = settle(c, "d25c", float(target), 6.0)
                out({"zoom_scale_to": f"{target/1000:.1f}x",
                     "call_ms": round(call, 1), "settle_ms": ms,
                     "now": read(c, "d25c"), "bar": read(c, "d25d"),
                     "focalposition": read(c, "focalposition"),
                     "f": read(c, "f-number")})
                time.sleep(0.8)
        else:
            out({"note": "Zoom Scale not writable in this state", "d25c": sc})

        # --- is `zoom` itself writable with a power-zoom lens? ---
        z = surf.get("zoom", {})
        out({"zoom_node_writable": z.get("readonly") is False, "zoom": z})
    finally:
        try:
            put(c, "d2dd", 0.0)
        except gp.GPhoto2Error:
            pass
        out({"record": "end", "surface_after": surface(c),
             "aperture": aperture_list(c),
             "battery": read(c, "batterylevel"),
             "overheat": read(c, "d251")})
        fh.close()
        try:
            c.exit()
        except gp.GPhoto2Error:
            pass
    print(f"\n-> {path}")
    print(f"-> baseline saved: baseline-kitlens-{stamp}.json")


if __name__ == "__main__":
    main()
