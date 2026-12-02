#!/usr/bin/env python3
"""Drive the SCORP Mini 3 Pro from the PS2 pad. (The gimbal only; `../remote.py` drives the camera as well.)

    left stick X          yaw   (right = right)              proportional
    left stick Y          pitch (up = pitch angle +)          proportional
    L2 / R2               roll left / right                   fixed speed while held (digital buttons)
    L2 + R2 together      roll RECENTRE: drive the roll back towards 0, then stop. Best effort: the gimbal
                          coasts ~8 deg after the last command, so it lands within a few degrees of 0
    L1                    dead-man (only with --deadman): motion only while held
    Start                 quit

    python3 gimbal/gimbal_remote.py                 # PREVIEW: reads the pad, shows what it would send, sends nothing
    python3 gimbal/gimbal_remote.py --go            # live

Host python (D-Bus + PyGObject for BlueZ); the pad is read through common/pad.py. The pad must be in analog mode
(its centre button lights up). All the gimbal logic is in gimbal_control.py; docs/01-gimbal-remote.md has the
measurements behind it.
"""
import argparse, json, os, select, signal, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..")                       # remotes/
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
from common.pad import find_pads, open_pads, read_events, PadState      # noqa: E402
from common.hostexec import ensure_dbus                                      # noqa: E402
ensure_dbus(__file__)      # started in the toolbox (no D-Bus)? relaunch on the host python
import gimbal_control as gc                                              # noqa: E402

ABS_X, ABS_Y = 0, 1
BTN_L2, BTN_R2, BTN_L1, BTN_START = 292, 293, 294, 297

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument("--go", action="store_true", help="really drive the gimbal (default is a preview)")
ap.add_argument("--delay", type=float, default=0.0, help="wait this long before reading the pad (time to get ready)")
ap.add_argument("--seconds", type=float, default=0.0, help="auto-quit after this long (0 = until Start)")
gc.add_arguments(ap)
args = ap.parse_args()
gc.check_arguments(args)

pads = find_pads()
if not pads:
    sys.exit("no PS2 adapter found (is the pad plugged in?)")
fds = open_pads(pads)

log = open(os.path.join(ROOT, "results", f"remote-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"), "w")
def emit(**kw):
    kw["t"] = round(time.time(), 3); log.write(json.dumps(kw) + "\n"); log.flush()

pad, quit_flag = PadState(), [False]
signal.signal(signal.SIGTERM, lambda *a: quit_flag.__setitem__(0, True))
gimbal = gc.GimbalController(args, emit=emit, live=args.go)
t_end = time.time() + args.seconds if args.seconds else None
last_draw = 0.0
try:
    try:
        gimbal.connect()
        gimbal.start()
    except gc.GimbalError as e:
        sys.exit(f"gimbal: {e}")
    print(f"pad: {', '.join(pads)}   {'LIVE' if args.go else 'PREVIEW (nothing is sent; add --go)'}   "
          f"max {args.max}  roll {args.roll_speed}  {'deadman L1' if args.deadman else ''}")
    print("left stick = yaw/pitch   L2/R2 = roll left/right   L2+R2 = recentre roll   Start = quit\n", flush=True)
    for i in range(int(args.delay), 0, -1):
        print(f"starting in {i} ...", flush=True); time.sleep(1)
    for fd in fds:                                        # drop anything queued while waiting
        read_events(fd)
    next_tick = time.time()
    while not quit_flag[0] and (t_end is None or time.time() < t_end):
        ready, _, _ = select.select(fds, [], [], max(0.0, next_tick - time.time()))
        for fd in ready:
            for code, val in pad.update(read_events(fd)):
                if code == BTN_START and val:
                    quit_flag[0] = True
        if time.time() < next_tick:
            continue
        next_tick += gc.TICK
        if time.time() - next_tick > 0.5:
            next_tick = time.time()
        gimbal.iterate()
        gimbal.tick(pad.axis(ABS_X), pad.axis(ABS_Y), BTN_L2 in pad.held, BTN_R2 in pad.held,
                    enabled=(BTN_L1 in pad.held) if args.deadman else True)
        if time.time() - last_draw > 0.1:
            last_draw = time.time()
            gimbal.log_pose()
            sys.stdout.write(f"\r {gimbal.status()}          "); sys.stdout.flush()
except KeyboardInterrupt:
    pass
finally:
    print("\nstopping ...", flush=True)
    gimbal.shutdown()
    peak = dict(gimbal.peak, raw_events=pad.raw_events, stick_events=pad.stick_events)
    emit(kind="end", peak=peak)
    print("peak values seen:", peak)
    if pad.raw_events and not pad.stick_events:
        print("NOTE: buttons arrived but the sticks were silent: the pad is probably in DIGITAL mode; press its centre Analog button.")
    print("log:", log.name)
