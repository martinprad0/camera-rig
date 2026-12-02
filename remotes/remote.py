#!/usr/bin/env python3
"""One PS2 pad, two devices: the SCORP Mini 3 Pro gimbal and the Sony ZV-E10 camera, at the same time.

    LEFT STICK            gimbal  yaw (X) and pitch (Y), proportional
    L2 / R2               gimbal  roll left / right (fixed speed while held)
    L2 + R2 together      gimbal  roll RECENTRE (drives the roll back towards 0, lands within a few degrees)
    L1                    gimbal  dead-man, only with --deadman

    RIGHT STICK  Y        camera  zoom (up = tele, down = wide, centre = stop)
    CIRCLE                camera  start / stop movie recording
    CROSS / TRIANGLE /    camera  select ISO / shutter speed / aperture
      SQUARE
    D-PAD UP / DOWN       camera  step the selected setting

    START                 quit (stops the gimbal, restores its settings, stops the zoom, closes the camera)

    python3 remote.py                 # PREVIEW: reads the pad and shows what it would do; connects to nothing
    python3 remote.py --go            # live: gimbal over Bluetooth, camera over Wi-Fi Direct

Requirements
  * Host python3 (D-Bus + PyGObject, for the gimbal's Bluetooth). Nothing to install: the pad is read straight from
    /dev/input (common/pad.py) and the camera's Wi-Fi client is pure Python.
  * The pad must be in ANALOG mode (its centre button lights up), or the sticks send nothing.
  * The gimbal must be connected in Bluetooth (`bluetoothctl connect XX:XX:XX:XX:XX:XX`).
  * The camera must be on, with PC Remote = On over Wi-Fi Direct, and this PC already joined to its DIRECT-... network
    (`sony/run.sh PASSWORD` joins it; `../zve10-camera/tools/wifi_hold.sh restore` gets the home network back).
  * USB to the camera is NOT available here: it needs pyusb, which only the `python` toolbox has. For USB use
    `sony/run.sh` (camera only).

If one device cannot be reached, the other still works and the start-up output says which is off (use --strict to
refuse to start instead). Neither device's own project knows about this script; it imports their protocol code:
`../scorp-gimbal/tools/feiyu/protocol.py` and `../zve10-camera/tools/backends.py`.

What --go changes on the devices, and undoes on exit:
  * gimbal: follow mode -> 4 (roll needs it) and the stored yaw/pitch joystick speed x2.5 (18 -> 45). Both are read
    back to confirm, and restored (also confirmed) when you quit.
  * camera: nothing until you press something. Circle records to the card; the d-pad changes ISO/shutter/aperture, and
    those changes STAY on the camera (`../zve10-camera/tools/restore_golden.py` restores them, over USB only).
"""
import argparse, json, os, select, signal, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "gimbal"))
sys.path.insert(0, os.path.join(HERE, "sony"))
from common.pad import find_pads, open_pads, read_events, PadState          # noqa: E402
from common.hostexec import ensure_dbus                                          # noqa: E402
ensure_dbus(__file__)      # started in the toolbox (no D-Bus)? relaunch on the host python
import gimbal_control as gc                                                  # noqa: E402
from camera_worker import CameraWorker, detect                               # noqa: E402

# Pad codes (docs/00-pad.md)
ABS_X, ABS_Y, ABS_Z, HAT0Y = 0, 1, 2, 17
BTN_TRIANGLE, BTN_CIRCLE, BTN_CROSS, BTN_SQUARE = 288, 289, 290, 291
BTN_L2, BTN_R2, BTN_L1, BTN_START = 292, 293, 294, 297
SELECT = {BTN_CROSS: "ISO", BTN_TRIANGLE: "Shutter", BTN_SQUARE: "Aperture"}
ZOOM_DEADZONE = 45        # raw units either side of the stick centre (127), as in the Sony remote

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument("--go", action="store_true", help="really drive the devices (default is a preview that connects to nothing)")
ap.add_argument("--no-gimbal", action="store_true", help="camera only")
ap.add_argument("--no-camera", action="store_true", help="gimbal only")
ap.add_argument("--strict", action="store_true", help="refuse to start unless every wanted device is reachable")
ap.add_argument("--delay", type=float, default=0.0, help="wait this long before reading the pad (time to get ready)")
ap.add_argument("--seconds", type=float, default=0.0, help="auto-quit after this long (0 = until Start)")
gc.add_arguments(ap)
args = ap.parse_args()
gc.check_arguments(args)
if args.no_gimbal and args.no_camera:
    sys.exit("--no-gimbal and --no-camera together leave nothing to drive")

pads = find_pads()
if not pads:
    sys.exit("no PS2 adapter found (is the pad plugged in?)")
fds = open_pads(pads)

log = open(os.path.join(HERE, "results", f"remote-all-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"), "w")
def emit(**kw):
    kw["t"] = round(time.time(), 3); log.write(json.dumps(kw) + "\n"); log.flush()

pad, quit_flag = PadState(), [False]
signal.signal(signal.SIGTERM, lambda *a: quit_flag.__setitem__(0, True))
gimbal, worker, backend = None, None, None
off = {}                                   # device -> why it is off, shown in the status display


def start_gimbal():
    global gimbal
    g = gc.GimbalController(args, emit=emit, live=args.go)
    try:
        g.connect()
        gimbal = g
        g.start()                          # a failure after this point still leaves `gimbal` set, so shutdown() restores
    except gc.GimbalError as e:
        off["gimbal"] = str(e)


def start_camera():
    global worker, backend
    backend, how, notes = detect("wifi")   # USB needs pyusb, which the host does not have
    for n in notes:
        print("  " + n)
    if backend is None:
        off["camera"] = "no camera found over Wi-Fi Direct (is this PC joined to its DIRECT-... network?)"
        return
    print(f"camera: {how}  [{backend.name}]", flush=True)
    w = CameraWorker(backend, refresh_every=1.0)
    w.start()
    for _ in range(120):                   # up to 30 s for the PTP/IP handshake
        if w.state["note"] != "connecting":
            break
        time.sleep(0.25)
    if not w.running:
        off["camera"] = w.state["note"]
        return
    worker = w


selected, zoom_dir = "ISO", 0
try:
    if args.go:
        if not args.no_gimbal:
            start_gimbal()
        if not args.no_camera:
            start_camera()
        if args.strict and off:
            sys.exit("; ".join(f"{k}: {v}" for k, v in off.items()))
    else:
        gimbal = gc.GimbalController(args, emit=emit, live=False)   # preview: nothing connected, nothing sent
    for dev, why in off.items():
        print(f"*** {dev.upper()} IS OFF: {why}", flush=True)
    wanted = [d for d in ("gimbal", "camera") if not getattr(args, "no_" + d)]
    if args.go and all(d in off for d in wanted):
        sys.exit("nothing to drive: every wanted device is unreachable")
    print(f"pad: {', '.join(pads)}   {'LIVE' if args.go else 'PREVIEW (nothing is sent; add --go)'}   "
          f"gimbal {'off' if 'gimbal' in off or args.no_gimbal else 'on'}   camera {'off' if 'camera' in off or args.no_camera else 'on'}")
    print("left stick = gimbal yaw/pitch  L2/R2 = roll  L2+R2 = recentre | right stick Y = zoom  Circle = record  "
          "X/Triangle/Square + d-pad = ISO/Shutter/Aperture | Start = quit\n", flush=True)
    for i in range(int(args.delay), 0, -1):
        print(f"starting in {i} ...", flush=True); time.sleep(1)
    for fd in fds:                                        # drop anything queued while waiting
        read_events(fd)

    tty = sys.stdout.isatty()
    if tty:
        sys.stdout.write("\n\n")
    t_end = time.time() + args.seconds if args.seconds else None
    next_tick = time.time()
    last_draw = last_plain = 0.0
    last_cam = None
    intent = ""                                           # preview: what the camera would have been told
    while not quit_flag[0] and (t_end is None or time.time() < t_end):
        ready, _, _ = select.select(fds, [], [], max(0.0, next_tick - time.time()))
        for fd in ready:
            for code, val in pad.update(read_events(fd)):
                if val != 1:
                    continue
                if code == BTN_START:
                    quit_flag[0] = True
                elif code in SELECT:
                    selected = SELECT[code]
                elif code == BTN_CIRCLE:
                    if worker:
                        worker.post("record", coalesce_key="record")
                    intent = "record toggle"
            for hat, val in pad.hat_presses:
                if hat == HAT0Y:                          # -1 = up = one step up
                    if worker:
                        worker.bump(selected, -val)
                    intent = f"{selected} {'+' if val < 0 else '-'}1 step"
        if time.time() < next_tick:
            continue
        next_tick += gc.TICK
        if time.time() - next_tick > 0.5:
            next_tick = time.time()

        # camera: zoom follows the right stick's vertical axis (up = tele)
        offset = pad.axis(ABS_Z) - 127
        want = 1 if offset < -ZOOM_DEADZONE else (-1 if offset > ZOOM_DEADZONE else 0)
        if want != zoom_dir:
            zoom_dir = want
            if worker:
                worker.post("zoom", want, coalesce_key="zoom")
            intent = {1: "zoom TELE", -1: "zoom WIDE", 0: "zoom stop"}[want]

        # gimbal
        if gimbal and "gimbal" not in off and not args.no_gimbal:
            gimbal.iterate()
            gimbal.tick(pad.axis(ABS_X), pad.axis(ABS_Y), BTN_L2 in pad.held, BTN_R2 in pad.held,
                        enabled=(BTN_L1 in pad.held) if args.deadman else True)

        if time.time() - last_draw > 0.1:
            last_draw = time.time()
            if gimbal and args.go and "gimbal" not in off:
                gimbal.log_pose()
            if worker:                                    # log camera events so a run can be checked afterwards
                with worker.lock:
                    cam_now = (worker.state.get("note"), worker.state.get("zoom"), worker.state.get("rec"))
                if cam_now != last_cam:
                    last_cam = cam_now
                    emit(kind="camera", note=cam_now[0], zoom=cam_now[1], rec=cam_now[2], selected=selected)
            gim = ("gimbal OFF" if args.no_gimbal or "gimbal" in off else "gimbal " + gimbal.status())
            if args.no_camera or "camera" in off:
                cam = "camera OFF"
            elif worker:
                cam = "camera " + worker.status(selected)
            else:
                cam = f"camera (preview) [{selected}] {intent}"
            if tty:
                sys.stdout.write(f"\033[2F\033[K{cam}\n\033[K{gim}\n"); sys.stdout.flush()
            elif time.time() - last_plain > 2.0:
                last_plain = time.time()
                print(f"{cam} || {gim}", flush=True)
except KeyboardInterrupt:
    pass
finally:
    print("\nstopping ...", flush=True)
    if worker:
        worker.running = False                # the worker's own cleanup stops the zoom and closes the camera
    if gimbal and args.go:
        gimbal.shutdown()
    if worker:
        worker.join(timeout=10)
    peak = dict(gimbal.peak if gimbal else {}, raw_events=pad.raw_events, stick_events=pad.stick_events)
    emit(kind="end", peak=peak, off=off)
    print("peak values seen:", peak)
    if pad.raw_events and not pad.stick_events:
        print("NOTE: buttons arrived but the sticks were silent: the pad is probably in DIGITAL mode; press its centre Analog button.")
    print("log:", log.name)
