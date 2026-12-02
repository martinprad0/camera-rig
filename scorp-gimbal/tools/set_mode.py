#!/usr/bin/env python3
"""Set the gimbal's follow mode (FOLLOW_MODE, cmd 50) and confirm it from the telemetry.

    python3 tools/set_mode.py 4            # dry run: prints the frame
    python3 tools/set_mode.py 4 --go       # send, then watch follow_mode for --watch seconds

Frame (docs/03): SET, dest 2, cmd 50, data [mode u8]. Modes this model lists: 0 LOCK,
1 COURSE_FOLLOW, 2 COURSE_PITCH_FOLLOW, 3 THREE_AXIS_FOLLOW, 4 LOCK_PLUS_R.
NOTE cmd 49 is RESTORE_THE_DEFAULT_SETTINGS: never send it. This tool only builds cmd 50.
"""
import argparse, json, os, sys, time
import dbus, dbus.mainloop.glib
from gi.repository import GLib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from feiyu.protocol import Parser, CmdId, CmdType, build, decode_gimbal_state

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
NAMES = {0: "LOCK", 1: "COURSE_FOLLOW", 2: "COURSE_PITCH_FOLLOW", 3: "THREE_AXIS_FOLLOW", 4: "LOCK_PLUS_R"}
ap = argparse.ArgumentParser()
ap.add_argument("mode", type=int, choices=sorted(NAMES))
ap.add_argument("--addr", default=os.environ.get("SCORP_ADDR"), required=not os.environ.get("SCORP_ADDR"), help="gimbal Bluetooth address (or set SCORP_ADDR)")
ap.add_argument("--go", action="store_true")
ap.add_argument("--watch", type=float, default=4.0)
args = ap.parse_args()

frame = build(2, CmdType.SET, 50, bytes([args.mode]))
print(f"frame: {frame.hex(' ')}   (follow mode -> {args.mode} {NAMES[args.mode]})")
if not args.go:
    sys.exit("dry run: nothing sent (add --go)")

dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
bus = dbus.SystemBus()
base = "/org/bluez/hci0/dev_" + args.addr.replace(":", "_")
objs = dbus.Interface(bus.get_object("org.bluez", "/"), "org.freedesktop.DBus.ObjectManager").GetManagedObjects()
if not objs.get(dbus.ObjectPath(base), {}).get("org.bluez.Device1", {}).get("Connected"):
    sys.exit("gimbal not connected")
chars = {str(i["org.bluez.GattCharacteristic1"]["UUID"])[4:8]: str(p) for p, i in objs.items()
         if str(p).startswith(base + "/") and "org.bluez.GattCharacteristic1" in i}
tx = dbus.Interface(bus.get_object("org.bluez", chars["ff01"]), "org.bluez.GattCharacteristic1")
rx = dbus.Interface(bus.get_object("org.bluez", chars["ff02"]), "org.bluez.GattCharacteristic1")

log = open(os.path.join(ROOT, "results", f"mode-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"), "w")
def emit(**kw):
    kw["t"] = round(time.time(), 3); log.write(json.dumps(kw) + "\n"); log.flush()

parser, st = Parser(), {"pose": None, "at": 0.0, "seen": []}
def on_props(iface, changed, inval, path=None):
    if iface != "org.bluez.GattCharacteristic1" or "Value" not in changed or str(path) != chars["ff02"]:
        return
    now = time.time()
    for f in parser.feed(bytes(changed["Value"])):
        emit(kind="rx", hex=f.encode().hex(), name=f.name, src=f.src, type=CmdType.NAMES.get(f.cmd_type))
        if f.cmd_id == CmdId.GIMBAL_STATE:
            st["pose"], st["at"] = decode_gimbal_state(f.data), now
            if not st["seen"] or st["seen"][-1] != st["pose"]["follow_mode"]:
                st["seen"].append(st["pose"]["follow_mode"])
        elif f.cmd_id != CmdId.USB_CAMERA_CONNECTION_STATE:
            print(f"RX {CmdType.NAMES.get(f.cmd_type)} {f.name}({f.cmd_id}) src={f.src} data={f.data.hex(' ')}")

bus.add_signal_receiver(on_props, dbus_interface="org.freedesktop.DBus.Properties",
                        signal_name="PropertiesChanged", path_keyword="path")
rx.StartNotify()
ctx = GLib.MainContext.default()
def pump(seconds):
    end = time.time() + seconds
    while time.time() < end:
        ctx.iteration(False); time.sleep(0.02)
try:
    pump(1.0)
    if st["pose"] is None or time.time() - st["at"] > 1.5:
        sys.exit("not sending: no fresh GIMBAL_STATE")
    b = st["pose"]; emit(kind="before", pose=b)
    print(f"before: follow_mode {b['follow_mode']} ({NAMES.get(b['follow_mode'], '?')})  "
          f"pitch {b['pitch_deg']:+.2f} roll {b['roll_deg']:+.2f} yaw {b['yaw_deg']:+.2f}")
    st["seen"] = [b["follow_mode"]]
    tx.WriteValue(list(frame), {"type": "command"}); emit(kind="tx", hex=frame.hex()); print("TX sent")
    pump(args.watch)
finally:
    try: rx.StopNotify()
    except dbus.DBusException: pass

a = st["pose"]
print(f"after:  follow_mode {a['follow_mode']} ({NAMES.get(a['follow_mode'], '?')})  "
      f"pitch {a['pitch_deg']:+.2f} roll {a['roll_deg']:+.2f} yaw {a['yaw_deg']:+.2f}   (modes seen: {st['seen']})")
emit(kind="result", pose=a, seen=st["seen"])
print("RESULT:", "mode changed as requested" if a["follow_mode"] == args.mode else "mode NOT changed")
print("log:", log.name)
