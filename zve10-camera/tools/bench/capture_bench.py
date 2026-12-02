#!/usr/bin/env python3.11
"""Shutter, burst, bracket, movie and autofocus latency -- and image throughput.

Run ONE MODE PER PROCESS. Capture is where libgphoto2's Sony driver is least
stable, and a mode that segfaults must not take the others down or skip the
cleanup that releases a held shutter button.

    toolbox run -c python python3.11 tools/bench/capture_bench.py --mode still
    ... --mode bracket | burst | movie | af | download

What each mode measures
  still     Single Shot. trigger -> call returns -> FILE_ADDED event -> download.
  bracket   Continuous Bracket 2.0 EV 3 Img. One trigger, three frames: time to
            each frame, so the frame-to-frame interval is visible.
  burst     Continuous Shooting Hi with the release held for one second, via
            Sony's button-emulation properties (ShutterHalfRelease 0xd2c1 +
            ShutterRelease 0xd2c2). Counts frames -> frames per second.
  movie     Start recording, hold one second, stop. Movie Recording State
            (0xd21d) is read throughout, so "the call returned" and "the body
            is actually recording" are separate numbers.
  af        Autofocus trigger to focus indication (0xd213) reporting lock.
  download  Pull every object the camera will admit to, timing the transfer.

SAFETY: a held shutter button is released in a `finally`, twice, because leaving
0xd2c2 pressed means the camera keeps shooting after this process exits.
"""

import argparse
import json
import sys
import time
from pathlib import Path

import gphoto2 as gp

ROOT = Path(__file__).resolve().parents[2]
RESULTS = ROOT / "results"
FRAMES = ROOT / "results" / "frames"

EVENT_NAMES = {
    gp.GP_EVENT_UNKNOWN: "UNKNOWN", gp.GP_EVENT_TIMEOUT: "TIMEOUT",
    gp.GP_EVENT_FILE_ADDED: "FILE_ADDED", gp.GP_EVENT_FOLDER_ADDED: "FOLDER_ADDED",
    gp.GP_EVENT_CAPTURE_COMPLETE: "CAPTURE_COMPLETE",
    gp.GP_EVENT_FILE_CHANGED: "FILE_CHANGED",
}
PRESSED, RELEASED = 2, 1          # Sony button-emulation enum


def put(camera, name, value):
    w = gp.gp_camera_get_single_config(camera, name)[1]
    t = w.get_type()
    w.set_value(float(value) if t == gp.GP_WIDGET_RANGE else
                int(float(value)) if t == gp.GP_WIDGET_TOGGLE else str(value))
    gp.gp_camera_set_single_config(camera, name, w)


def get(camera, name):
    try:
        return str(gp.gp_camera_get_single_config(camera, name)[1].get_value())
    except gp.GPhoto2Error as e:
        return f"<{e}>"


def settle(camera, name, want, timeout=4.0):
    """Wait until the body reports `want`; a write is not live when it returns."""
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < timeout:
        camera.wait_for_event(100)
        if get(camera, name) == str(want):
            return (time.perf_counter() - t0) * 1000
    return None


def drain(camera, seconds, t0, log):
    """Collect events for `seconds`, timestamped relative to t0."""
    end = time.perf_counter() + seconds
    while time.perf_counter() < end:
        etype, data = camera.wait_for_event(120)
        if etype == gp.GP_EVENT_TIMEOUT:
            continue
        rec = {"ms": round((time.perf_counter() - t0) * 1000, 1),
               "event": EVENT_NAMES.get(etype, str(etype))}
        if etype in (gp.GP_EVENT_FILE_ADDED, gp.GP_EVENT_FILE_CHANGED):
            rec["folder"], rec["name"] = data.folder, data.name
        log.append(rec)
    return log


def fetch(camera, folder, name, save=True):
    """Download one object; returns bytes and elapsed ms."""
    t0 = time.perf_counter()
    cf = camera.file_get(folder, name, gp.GP_FILE_TYPE_NORMAL)
    data = memoryview(cf.get_data_and_size())
    ms = (time.perf_counter() - t0) * 1000
    if save:
        FRAMES.mkdir(parents=True, exist_ok=True)
        (FRAMES / name).write_bytes(data)
    return len(data), ms


# ---------------------------------------------------------------- modes

def mode_still(camera, out, args):
    put(camera, "capturemode", "Single Shot")
    settle(camera, "capturemode", "Single Shot")
    for i in range(args.n):
        t0 = time.perf_counter()
        try:
            path = camera.capture(gp.GP_CAPTURE_IMAGE)
        except gp.GPhoto2Error as e:
            out({"shot": i, "error": str(e)}); time.sleep(1.5); continue
        returned = (time.perf_counter() - t0) * 1000
        rec = {"shot": i, "capture_call_ms": round(returned, 1),
               "folder": path.folder, "name": path.name,
               "objects_in_memory": get(camera, "d215")}
        try:
            nbytes, dl = fetch(camera, path.folder, path.name)
            rec.update({"bytes": nbytes, "download_ms": round(dl, 1),
                        "download_MBps": round(nbytes / 1e6 / (dl / 1000), 2)})
        except gp.GPhoto2Error as e:
            rec["download_error"] = str(e)
        rec["events"] = drain(camera, 1.0, t0, [])
        out(rec)
        time.sleep(1.2)


def mode_bracket(camera, out, args):
    mode = "Continuous Bracket 2.0 EV 3 Img."
    put(camera, "capturemode", mode)
    if settle(camera, "capturemode", mode) is None:
        out({"error": f"could not select {mode!r}"}); return
    before = shots_left(camera)
    t0 = time.perf_counter()
    try:
        camera.trigger_capture()
    except gp.GPhoto2Error as e:
        out({"error": f"trigger_capture: {e}"}); return
    trig = (time.perf_counter() - t0) * 1000
    events = drain(camera, 8.0, t0, [])
    after = shots_left(camera)
    files = [e for e in events if e["event"] == "FILE_ADDED"]
    out({"mode": mode, "trigger_call_ms": round(trig, 1),
         "shots_left_before": before, "shots_left_after": after,
         "frames_written": int(before - after) if None not in (before, after) else None,
         "file_added_events": len(files),
         "frame_ms": [f["ms"] for f in files],
         "interval_ms": [round(b["ms"] - a["ms"], 1)
                         for a, b in zip(files, files[1:])],
         "events": events})


def shots_left(camera):
    """Frames remaining on the card. The only way to count what was actually shot:
    PC Remote exposes no storage and emits no FILE_ADDED, so the shutter is
    counted indirectly by watching this number fall."""
    try:
        return float(camera.get_config().get_child_by_name("d249").get_value())
    except gp.GPhoto2Error:
        return None


def mode_trigger(camera, out, args):
    """Shutter latency: how long trigger_capture() takes, and does it fire."""
    mode = "Single Shot"
    put(camera, "capturemode", mode)
    settle(camera, "capturemode", mode, 6.0)
    out({"capturemode_now": get(camera, "capturemode")})
    for i in range(args.n):
        before = shots_left(camera)
        t0 = time.perf_counter()
        try:
            camera.trigger_capture()
        except gp.GPhoto2Error as e:
            out({"shot": i, "error": str(e)}); time.sleep(1.5); continue
        call_ms = (time.perf_counter() - t0) * 1000
        events = drain(camera, 2.5, t0, [])
        after = shots_left(camera)
        out({"shot": i, "trigger_call_ms": round(call_ms, 1),
             "shots_left_before": before, "shots_left_after": after,
             "frames_written": int(before - after) if None not in (before, after) else None,
             "events": events})
        time.sleep(1.0)


def mode_burst(camera, out, args):
    """Fastest PC-driven burst: hammer trigger_capture() for `hold` seconds.

    The body offers Continuous Shooting Hi, but the release cannot be HELD over
    USB (0xd2c1/0xd2c2 are accepted and do nothing on this model), so the rate a
    PC can achieve is set by how fast trigger_capture() round trips -- not by the
    camera's 11 fps mechanical ceiling.
    """
    mode = "Continuous Shooting Hi"
    put(camera, "capturemode", mode)
    if settle(camera, "capturemode", mode, 6.0) is None:
        out({"warning": f"{mode!r} not confirmed; now "
                        f"{get(camera, 'capturemode')!r}"})
    before = shots_left(camera)
    t0 = time.perf_counter()
    calls, lat = 0, []
    while time.perf_counter() - t0 < args.hold:
        t1 = time.perf_counter()
        try:
            camera.trigger_capture()
        except gp.GPhoto2Error as e:
            out({"call": calls, "error": str(e)}); break
        lat.append((time.perf_counter() - t1) * 1000)
        calls += 1
    window_ms = (time.perf_counter() - t0) * 1000
    events = drain(camera, 5.0, t0, [])
    after = shots_left(camera)
    frames = int(before - after) if None not in (before, after) else None
    out({"mode": get(camera, "capturemode"), "held_s": args.hold,
         "triggers_sent": calls, "window_ms": round(window_ms, 1),
         "trigger_ms": [round(x, 1) for x in lat],
         "shots_left_before": before, "shots_left_after": after,
         "frames_written": frames,
         "fps": round(frames / (args.hold), 2) if frames else 0,
         "events": events})


def mode_movie(camera, out, args):
    before = get(camera, "d21d")
    t0 = time.perf_counter()
    started = None
    try:
        put(camera, "movie", 1)
        call_ms = (time.perf_counter() - t0) * 1000
        # 0xd21d Movie Recording State: when does the body actually roll?
        while time.perf_counter() - t0 < 4.0:
            camera.wait_for_event(60)
            st = get(camera, "d21d")
            if st != before:
                started = ((time.perf_counter() - t0) * 1000, st)
                break
        time.sleep(args.hold)
        t1 = time.perf_counter()
        put(camera, "movie", 0)
        stop_call_ms = (time.perf_counter() - t1) * 1000
        stopped = None
        while time.perf_counter() - t1 < 6.0:
            camera.wait_for_event(60)
            if get(camera, "d21d") == before:
                stopped = (time.perf_counter() - t1) * 1000
                break
    finally:
        try:
            put(camera, "movie", 0)                   # never leave it recording
        except gp.GPhoto2Error:
            pass
    out({"state_before": before, "start_call_ms": round(call_ms, 1),
         "rolling_after_ms": round(started[0], 1) if started else None,
         "state_while_recording": started[1] if started else None,
         "held_s": args.hold,
         "stop_call_ms": round(stop_call_ms, 1),
         "stopped_after_ms": round(stopped, 1) if stopped else None,
         "state_after": get(camera, "d21d"),
         "overheat": get(camera, "d251")})


def mode_af(camera, out, args):
    original = get(camera, "focusmode")
    put(camera, "focusmode", "AF-A")
    settle(camera, "focusmode", "AF-A")
    try:
        for i in range(args.n):
            put(camera, "d2c1", RELEASED); time.sleep(0.6)
            before = get(camera, "d213")
            t0 = time.perf_counter()
            try:
                put(camera, "d2c1", PRESSED)          # half press drives AF
            except gp.GPhoto2Error as e:
                out({"shot": i, "error": str(e)}); break
            call_ms = (time.perf_counter() - t0) * 1000
            lock_ms, state = None, before
            while time.perf_counter() - t0 < 5.0:
                camera.wait_for_event(60)
                state = get(camera, "d213")
                if state != before:
                    lock_ms = (time.perf_counter() - t0) * 1000
                    break
            put(camera, "d2c1", RELEASED)
            out({"shot": i, "halfpress_call_ms": round(call_ms, 1),
                 "focus_state_before": before, "focus_state_after": state,
                 "lock_ms": round(lock_ms, 1) if lock_ms else None,
                 "focal_position": get(camera, "d24c")})
            time.sleep(0.8)
    finally:
        try:
            put(camera, "d2c1", RELEASED)
            put(camera, "focusmode", original)
            settle(camera, "focusmode", original)
        except gp.GPhoto2Error:
            pass


def mode_download(camera, out, args):
    """Can we read images off the body at all, and how fast?"""
    try:
        info = [{k: getattr(s, k) for k in ("description", "capacitykbytes",
                                            "freekbytes", "freeimages")
                 if hasattr(s, k)} for s in camera.get_storageinfo()]
    except gp.GPhoto2Error as e:
        info = f"get_storageinfo failed: {e}"
    out({"storage": info})
    seen = []
    def walk(folder, depth=0):
        if depth > 5:
            return
        try:
            for name, _ in camera.folder_list_files(folder):
                seen.append((folder, name))
            for name, _ in camera.folder_list_folders(folder):
                walk(folder.rstrip("/") + "/" + name, depth + 1)
        except gp.GPhoto2Error as e:
            out({"folder": folder, "list_error": str(e)})
    walk("/")
    out({"objects_listed": len(seen)})
    for folder, name in seen[:args.n]:
        try:
            nbytes, ms = fetch(camera, folder, name)
            out({"folder": folder, "name": name, "bytes": nbytes,
                 "download_ms": round(ms, 1),
                 "MBps": round(nbytes / 1e6 / (ms / 1000), 2)})
        except gp.GPhoto2Error as e:
            out({"folder": folder, "name": name, "download_error": str(e)})


MODES = {"still": mode_still, "bracket": mode_bracket, "burst": mode_burst,
         "trigger": mode_trigger,
         "movie": mode_movie, "af": mode_af, "download": mode_download}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", required=True, choices=sorted(MODES))
    ap.add_argument("-n", type=int, default=3)
    ap.add_argument("--hold", type=float, default=1.0,
                    help="seconds to hold the release / record for")
    args = ap.parse_args()

    RESULTS.mkdir(exist_ok=True)
    path = RESULTS / f"capture-{args.mode}-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"
    camera = gp.Camera()
    camera.init()
    fh = path.open("w")

    def out(rec):
        fh.write(json.dumps(rec) + "\n"); fh.flush()
        print(json.dumps(rec)[:600], file=sys.stderr)

    original = {k: get(camera, k) for k in ("capturemode", "focusmode",
                                           "capturetarget", "imagequality")}
    # The FIRST property write after init() is silently discarded by this body
    # (reproduced: write #1 never lands whatever its value, #2 onwards do).
    # Spend it on a write that changes nothing.
    try:
        put(camera, "capturemode", original["capturemode"])
        time.sleep(0.6)
    except gp.GPhoto2Error:
        pass
    out({"record": "header", "mode": args.mode,
         "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
         "libgphoto2": gp.gp_library_version(gp.GP_VERSION_SHORT)[0],
         "originals": original, "battery": get(camera, "batterylevel")})
    try:
        MODES[args.mode](camera, out, args)
    finally:
        for name, val in original.items():
            try:
                put(camera, name, val); settle(camera, name, val, 3.0)
            except gp.GPhoto2Error:
                pass
        out({"record": "end", "restored": {k: get(camera, k) for k in original},
             "battery": get(camera, "batterylevel"), "overheat": get(camera, "d251")})
        fh.close()
        try:
            camera.exit()
        except gp.GPhoto2Error:
            pass
    print(f"\n-> {path}", file=sys.stderr)


if __name__ == "__main__":
    main()
