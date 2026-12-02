#!/usr/bin/env python3
"""Send ONE "rotate to specified angle" command (ROTATE_SPECIFIED_ANGLE, cmd 93) and watch.

    python3 tools/rotate.py --deg -90              # dry run: prints the frame, sends nothing
    python3 tools/rotate.py --deg -90 --go         # actually sends it

Frame, from AkCmdWriter + AkGeneralParamsRequester (docs/03-decompiled-protocol.md):
    SET, dest 2, cmd 93, data = [axis u8][angle s16 in TENTHS of a degree]
    axis: 0 yaw ("course"), 1 roll, 2 pitch
The angle is treated as an absolute target in the same frame as the GIMBAL_STATE telemetry;
that is inferred from how the app uses it and is confirmed (or not) by this run.

Safety: requires a fresh GIMBAL_STATE before sending, sends exactly one command, then only
listens. Ctrl-C sends a joystick-zero frame (a stop) and exits. Every frame in both directions
is logged to results/rotate-*.jsonl.
"""
import argparse, json, os, struct, sys, time
import dbus, dbus.mainloop.glib
from gi.repository import GLib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from feiyu.protocol import Parser, CmdId, CmdType, build, joystick, decode_gimbal_state

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
AXES = {"yaw": 0, "roll": 1, "pitch": 2}
DEST = 2            # AkGeneralParamsRequester.getDest default for cmd 93; M3P has no override

ap = argparse.ArgumentParser()
ap.add_argument("--addr", default=os.environ.get("SCORP_ADDR"), required=not os.environ.get("SCORP_ADDR"), help="gimbal Bluetooth address (or set SCORP_ADDR)")
ap.add_argument("--axis", choices=AXES, default="yaw")
ap.add_argument("--deg", type=float, required=True, help="target angle in degrees")
ap.add_argument("--go", action="store_true", help="really send; without it this is a dry run")
ap.add_argument("--max-seconds", type=float, default=15.0, help="how long to watch after sending")
ap.add_argument("--tolerance", type=float, default=0.6, help="degrees; arrived when within this")
args = ap.parse_args()

if abs(args.deg) > 180:
    sys.exit("refusing: |angle| > 180")
frame = build(DEST, CmdType.SET, 93, bytes([AXES[args.axis]]) + struct.pack("<h", round(args.deg * 10)))
print(f"frame: {frame.hex(' ')}   ({args.axis} -> {args.deg:+.1f} deg)")
if not args.go:
    sys.exit("dry run: nothing sent (add --go)")

dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
bus = dbus.SystemBus()
base = "/org/bluez/hci0/dev_" + args.addr.replace(":", "_")
objs = dbus.Interface(bus.get_object("org.bluez", "/"), "org.freedesktop.DBus.ObjectManager").GetManagedObjects()
if not objs.get(dbus.ObjectPath(base), {}).get("org.bluez.Device1", {}).get("Connected"):
    sys.exit("gimbal not connected")
path = {}
for p, i in objs.items():
    if str(p).startswith(base + "/") and "org.bluez.GattCharacteristic1" in i:
        path[str(i["org.bluez.GattCharacteristic1"]["UUID"])[4:8]] = str(p)
tx_char = dbus.Interface(bus.get_object("org.bluez", path["ff01"]), "org.bluez.GattCharacteristic1")
rx_char = dbus.Interface(bus.get_object("org.bluez", path["ff02"]), "org.bluez.GattCharacteristic1")

log = open(os.path.join(ROOT, "results", f"rotate-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"), "w")
def emit(**kw):
    kw["t"] = round(time.time(), 3); log.write(json.dumps(kw) + "\n"); log.flush()

parser, state = Parser(), {"pose": None, "at": 0.0, "sent_at": None, "arrived_since": None, "done": None,
                            "last_v": None, "moved_at": 0.0}
loop = GLib.MainLoop()
yaw_key = {"yaw": "yaw_deg", "roll": "roll_deg", "pitch": "pitch_deg"}[args.axis]

def send(raw, label):
    tx_char.WriteValue(list(raw), {"type": "command"})
    emit(kind="tx", label=label, hex=raw.hex()); print(f"TX {label}: {raw.hex(' ')}")

def finish(why):
    state["done"] = why; loop.quit()

last_print = [0.0]
def on_props(iface, changed, inval, path=None):
    if iface != "org.bluez.GattCharacteristic1" or "Value" not in changed or str(path) != path_ff02:
        return
    now = time.time()
    for f in parser.feed(bytes(changed["Value"])):
        emit(kind="rx", hex=f.encode().hex(), name=f.name, type=CmdType.NAMES.get(f.cmd_type), src=f.src)
        if f.cmd_id == CmdId.GIMBAL_STATE:
            state["pose"], state["at"] = decode_gimbal_state(f.data), now
            if state["sent_at"] is not None:
                v = state["pose"][yaw_key]
                if now - last_print[0] >= 0.5:
                    print(f"  t+{now - state['sent_at']:4.1f}s  {args.axis} {v:+8.2f}  (target {args.deg:+.1f})")
                    last_print[0] = now
                # Settled short of the target (e.g. a travel limit): the pose stopped changing.
                if state["last_v"] is None or abs(v - state["last_v"]) > 0.05:
                    state["last_v"], state["moved_at"] = v, now
                elif now - state["moved_at"] >= 2.0 and abs(v - args.deg) > args.tolerance:
                    finish(f"settled at {v:+.2f}, short of target (limit?)")
                if abs(v - args.deg) <= args.tolerance:
                    state["arrived_since"] = state["arrived_since"] or now
                    if now - state["arrived_since"] >= 1.0:
                        finish("arrived")
                else:
                    state["arrived_since"] = None
        elif f.cmd_id == 93 or f.cmd_type in (CmdType.RESPONSE_SET, CmdType.RESPONSE_GET):
            print(f"RX {CmdType.NAMES.get(f.cmd_type)} {f.name}({f.cmd_id}) src={f.src} data={f.data.hex(' ')}")

path_ff02 = path["ff02"]
bus.add_signal_receiver(on_props, dbus_interface="org.freedesktop.DBus.Properties",
                        signal_name="PropertiesChanged", path_keyword="path")
rx_char.StartNotify()
try:
    # Need a fresh pose before sending anything: poll for one, give up after 2.5 s.
    t0 = time.time()
    def wait_for_pose():
        if state["pose"] is not None:
            loop.quit(); return False
        if time.time() - t0 > 2.5:
            finish("no GIMBAL_STATE within 2.5s"); return False
        return True
    GLib.timeout_add(100, wait_for_pose)
    loop.run()
    if state["done"] or time.time() - state["at"] > 1.5:
        sys.exit(f"not sending: {state['done'] or 'stale telemetry'}")
    before = state["pose"]
    print(f"before: pitch {before['pitch_deg']:+.2f}  roll {before['roll_deg']:+.2f}  yaw {before['yaw_deg']:+.2f}  follow {before['follow_mode']}")
    emit(kind="before", pose=before)

    send(frame, f"ROTATE_SPECIFIED_ANGLE {args.axis} {args.deg}")
    state["sent_at"] = time.time()
    def on_timeout():
        if state["done"] is None:
            finish("timeout")
        return False
    GLib.timeout_add(int(args.max_seconds * 1000), on_timeout)
    loop.run()
except KeyboardInterrupt:
    print("interrupted: sending joystick zero")
    send(joystick(0, 0), "joystick zero (stop)")
    state["done"] = "interrupted"
finally:
    try: rx_char.StopNotify()
    except dbus.DBusException: pass

p = state["pose"]
print(f"\nresult: {state['done']}")
if p:
    print(f"after:  pitch {p['pitch_deg']:+.2f}  roll {p['roll_deg']:+.2f}  yaw {p['yaw_deg']:+.2f}  follow {p['follow_mode']}")
emit(kind="result", result=state["done"], pose=p)
print("log:", log.name)
