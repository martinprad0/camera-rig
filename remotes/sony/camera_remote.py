#!/usr/bin/env python3
"""Drive the ZV-E10 from a PS2 controller, over whichever transport is live.

    right stick, Y axis   zoom: up = tele, down = wide, centre = stop
    Circle                toggle movie recording
    X / Triangle / Square select ISO / shutter speed / aperture
    d-pad up / down       step the selected parameter
    Start                 quit

The transport is detected at startup the way tools/probe_connections.py does it:
USB first, because it does not depend on a menu screen staying open, then Wi-Fi.
What the pad can do differs by transport, and the display says which is in use:

Both transports now speak raw Sony PTP and have identical capabilities,
including zoom. The USB path talks to the bulk endpoints directly rather than
through libgphoto2, which cannot send SDIOControlDevice and so made zoom look
like a USB limitation when it was a library one.

Three behaviours are worth knowing before reading the code:

* Camera I/O runs on a worker thread. Writes take 200 ms to 1.2 s and a refresh
  takes ~90 ms, so doing either on the input loop would make the pad feel dead
  for a second at a time. The input loop only ever posts intents.

* Rapid presses are PREDICTED, not re-derived. Each press advances a local
  target immediately; the worker writes towards the newest one. Re-deriving
  "one step from what the camera last reported" made three fast presses land
  one step, because reads lag writes by about a second and presses two and
  three recomputed the same target.

* Relative controls are PACED, not acknowledged. Confirming each step by
  polling both mis-detected limits and starved the next write; sending one
  step every 0.9 s delivered 5 of 5 notches.
"""

import os
import selectors
import sys
import time

import evdev
from evdev import ecodes

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from camera_worker import CameraWorker, PARAMS, detect   # the worker thread; it imports the camera code from ../../zve10-camera

BTN_TRIANGLE, BTN_CIRCLE, BTN_CROSS, BTN_SQUARE = 288, 289, 290, 291
BTN_START = 297
# Right stick VERTICAL. On this adapter ABS_RZ is the HORIZONTAL axis and
# ABS_Z the vertical one, the opposite of the usual convention -- confirmed by
# the zoom responding to left/right while it was mapped to ABS_RZ.
AXIS_ZOOM = ecodes.ABS_Z
AXIS_DPAD_Y = ecodes.ABS_HAT0Y          # -1 = up, +1 = down
CENTRE, DEADZONE = 127, 45
SELECT = {BTN_CROSS: "ISO", BTN_TRIANGLE: "Shutter", BTN_SQUARE: "Aperture"}


def find_pads():
    """Every port of the adapter, not just the first.

    The 0810:0001 adapter exposes TWO identical event devices, one per socket,
    and the pad is not necessarily on the lower numbered node -- here it sits on
    event11 while event12 is empty. Reading only the first match rendered a
    perfect status line that no button ever reached.
    """
    pads = []
    for path in evdev.list_devices():
        try:
            d = evdev.InputDevice(path)
        except OSError:
            continue
        if "Joystick" in d.name or "PSX" in d.name:
            caps = d.capabilities()
            if ecodes.EV_KEY in caps and ecodes.EV_ABS in caps:
                pads.append(d)
    return pads


def main():
    import argparse
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--transport", choices=("usb", "wifi"),
                    help="force one transport instead of detecting")
    args = ap.parse_args()

    pads = find_pads()
    if not pads:
        print("no PS2 adapter found on /dev/input/*")
        return 1
    print("controller: " + ", ".join(d.path for d in pads) + f"  {pads[0].name!r}")

    backend, how, notes = detect(args.transport)
    for n in notes:
        print("  " + n)
    if backend is None:
        print("\nno camera on any transport.")
        print("Run tools/probe_connections.py for a full diagnosis.")
        return 1
    print(f"camera:     {how}  [{backend.name}]")

    worker = CameraWorker(backend, refresh_every=1.5 if how == "USB" else 1.0)
    worker.start()
    for _ in range(120):
        if worker.state["note"] not in ("connecting",):
            break
        time.sleep(0.25)
    if not worker.running:
        print(f"\n{worker.state['note']}")
        return 1

    selected = "ISO"
    zoom_dir = 0
    sel = selectors.DefaultSelector()
    for d in pads:
        sel.register(d, selectors.EVENT_READ)
    last_line = None

    print("\nright stick Y = zoom   Circle = record   "
          "X/Triangle/Square = ISO/Shutter/Aperture   d-pad = adjust   Start = quit")
    print()
    try:
        while True:
            for key, _ in sel.select(timeout=0.1):
                for ev in key.fileobj.read():
                    if ev.type == ecodes.EV_KEY and ev.value == 1:
                        if ev.code in SELECT:
                            selected = SELECT[ev.code]
                        elif ev.code == BTN_CIRCLE:
                            worker.post("record", coalesce_key="record")
                        elif ev.code == BTN_START:
                            raise KeyboardInterrupt
                    elif ev.type == ecodes.EV_ABS:
                        if ev.code == AXIS_ZOOM:
                            off = ev.value - CENTRE
                            want = 1 if off < -DEADZONE else (
                                -1 if off > DEADZONE else 0)
                            if want != zoom_dir:
                                zoom_dir = want
                                worker.post("zoom", want, coalesce_key="zoom")
                        elif ev.code == AXIS_DPAD_Y and ev.value != 0:
                            worker.bump(selected, -ev.value)

            with worker.lock:
                s = dict(worker.state)
                lagging = set(worker.targets) | {k for k, v in worker.steps.items() if v}
            zoom = s.get("zoom")
            zoom_txt = f"zoom {zoom:3d}/100" if zoom is not None else "zoom  --  "
            line = (f"\r {'REC' if s.get('rec') else '   '}  {zoom_txt}  "
                    + "  ".join(
                        f"{'[' if n == selected else ' '}{n} "
                        f"{backend.fmt(n, s.get(n))}{'*' if n in lagging else ''}"
                        f"{']' if n == selected else ' '}"
                        for n in PARAMS)
                    + f"   {s.get('note', '')[:44]:<44}")
            if line != last_line:
                last_line = line
                sys.stdout.write(line)
                sys.stdout.flush()
    except KeyboardInterrupt:
        print("\nstopping")
    finally:
        worker.running = False
        worker.join(timeout=10)
    return 0


if __name__ == "__main__":
    sys.exit(main())
