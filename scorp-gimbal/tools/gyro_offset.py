#!/usr/bin/env python3
"""EXPERIMENTAL: drive the gimbal with the app's phone-gyro "relative rotate" command (cmd 115).

    python3 tools/gyro_offset.py --roll 30               # dry run: prints frames only
    python3 tools/gyro_offset.py --roll 30 --go          # stream for --hold seconds, then end

Why this exists: ROTATE_SPECIFIED_ANGLE (cmd 93) ignores the roll axis (tested; the app only
ever uses it for yaw and pitch). The only roll path in the app is ROTATE_RELATIVE_ANGLE, built
by AkGeneralParamsRequester (request id 103 -> cmd 115) from the phone-gyroscope feature:

    SET, dest 9, cmd 115, data = [course s16][roll s16][pitch s16][flag u8]
    angles in TENTHS of a degree, as offsets from where the "following" began; flag 1 = active
    end of feature: [0, 0, 0, 0]

The app STREAMS this at sensor rate, so this tool streams too (--rate Hz), then sends the end
frame. Behaviour (does it hold the offset? does the end frame snap back?) is what we are here to
learn. Every frame either way is logged to results/gyro-*.jsonl. Ctrl-C sends the end frame.
"""
import argparse, json, os, struct, sys, time
import dbus, dbus.mainloop.glib
from gi.repository import GLib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from feiyu.protocol import Parser, CmdId, CmdType, build, joystick, decode_gimbal_state

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
ap = argparse.ArgumentParser()
ap.add_argument("--addr", default=os.environ.get("SCORP_ADDR"), required=not os.environ.get("SCORP_ADDR"), help="gimbal Bluetooth address (or set SCORP_ADDR)")
ap.add_argument("--yaw", type=float, default=0.0, help="degrees, offset")
ap.add_argument("--roll", type=float, default=0.0)
ap.add_argument("--pitch", type=float, default=0.0)
ap.add_argument("--dest", type=int, default=9, help="the app's gyro feature uses 9")
ap.add_argument("--hold", type=float, default=3.0, help="seconds to stream the offset")
ap.add_argument("--rate", type=float, default=20.0, help="frames per second while streaming")
ap.add_argument("--settle", type=float, default=3.0, help="seconds to watch after the end frame")
ap.add_argument("--go", action="store_true")
args = ap.parse_args()

if max(abs(args.yaw), abs(args.roll), abs(args.pitch)) > 45:
    sys.exit("refusing: any offset above 45 degrees (this is an experimental command)")
t10 = lambda d: round(d * 10)
active = build(args.dest, CmdType.SET, 115, struct.pack("<hhhB", t10(args.yaw), t10(args.roll), t10(args.pitch), 1))
end = build(args.dest, CmdType.SET, 115, struct.pack("<hhhB", 0, 0, 0, 0))
print(f"stream frame: {active.hex(' ')}\nend frame:    {end.hex(' ')}")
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

log = open(os.path.join(ROOT, "results", f"gyro-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"), "w")
def emit(**kw):
    kw["t"] = round(time.time(), 3); log.write(json.dumps(kw) + "\n"); log.flush()

parser, st = Parser(), {"pose": None, "at": 0.0, "t0": None, "last_print": 0.0, "n_tx": 0}
loop = GLib.MainLoop()

def write(raw, label):
    tx.WriteValue(list(raw), {"type": "command"}); emit(kind="tx", label=label, hex=raw.hex())

def on_props(iface, changed, inval, path=None):
    if iface != "org.bluez.GattCharacteristic1" or "Value" not in changed or str(path) != chars["ff02"]:
        return
    now = time.time()
    for f in parser.feed(bytes(changed["Value"])):
        emit(kind="rx", hex=f.encode().hex(), name=f.name, src=f.src, type=CmdType.NAMES.get(f.cmd_type))
        if f.cmd_id == CmdId.GIMBAL_STATE:
            st["pose"], st["at"] = decode_gimbal_state(f.data), now
            if st["t0"] and now - st["last_print"] >= 0.5:
                p = st["pose"]; st["last_print"] = now
                print(f"  t+{now - st['t0']:4.1f}s  yaw {p['yaw_deg']:+7.2f}  roll {p['roll_deg']:+7.2f}  pitch {p['pitch_deg']:+7.2f}")
        elif f.cmd_type != CmdType.PUSH or f.cmd_id not in (CmdId.USB_CAMERA_CONNECTION_STATE,):
            print(f"RX {CmdType.NAMES.get(f.cmd_type)} {f.name}({f.cmd_id}) src={f.src} data={f.data.hex(' ')}")

bus.add_signal_receiver(on_props, dbus_interface="org.freedesktop.DBus.Properties",
                        signal_name="PropertiesChanged", path_keyword="path")
rx.StartNotify()
try:
    t = time.time()
    while st["pose"] is None and time.time() - t < 2.5:
        GLib.MainContext.default().iteration(False); time.sleep(0.02)
    if st["pose"] is None or time.time() - st["at"] > 1.5:
        sys.exit("not sending: no fresh GIMBAL_STATE")
    b = st["pose"]; emit(kind="before", pose=b)
    print(f"before: yaw {b['yaw_deg']:+.2f}  roll {b['roll_deg']:+.2f}  pitch {b['pitch_deg']:+.2f}  follow {b['follow_mode']}")

    st["t0"] = time.time()
    def stream():
        if time.time() - st["t0"] >= args.hold:
            return False
        write(active, "stream"); st["n_tx"] += 1
        return True
    def finish_stream():
        write(end, "END"); print(f"TX END after {st['n_tx']} stream frames: {end.hex(' ')}")
        GLib.timeout_add(int(args.settle * 1000), lambda: loop.quit() and False)
        return False
    GLib.timeout_add(int(1000 / args.rate), stream)
    GLib.timeout_add(int(args.hold * 1000) + 60, finish_stream)
    print(f"streaming {args.rate:.0f} Hz for {args.hold:.0f}s ...")
    loop.run()
except KeyboardInterrupt:
    print("interrupted: sending END and a joystick zero")
    write(end, "END (interrupt)"); write(joystick(0, 0), "joystick zero")
finally:
    try: rx.StopNotify()
    except dbus.DBusException: pass

p = st["pose"]
print(f"after:  yaw {p['yaw_deg']:+.2f}  roll {p['roll_deg']:+.2f}  pitch {p['pitch_deg']:+.2f}  follow {p['follow_mode']}")
emit(kind="result", pose=p); print("log:", log.name)
