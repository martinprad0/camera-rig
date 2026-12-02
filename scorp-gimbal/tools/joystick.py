#!/usr/bin/env python3
"""Stream the app's CONTROL_JOYSTICK (cmd 14) for a short burst, then its stop sequence.

    python3 tools/joystick.py --course 60 --enable-roll              # dry run
    python3 tools/joystick.py --course 60 --enable-roll --go --seconds 1

Frame (docs/03): PUSH, dest 0, cmd 14, data [roll_enable u8][course s16][pitch s16], values +-255.
Mimics the app: a frame every 30 ms while active; afterwards zeros every 30 ms for 1000 ms, keeping
roll_enable set for the first 14 zero frames (JoystickController + M3P config). With --enable-roll the
app's on-screen joystick drives ROLL with the `course` value (isControlRoll); that mapping is what this
tool is here to test, and speed/direction are unknown, so start small.

Safety: refuses values > 120; aborts to zeros as soon as ANY axis is more than --abort-deg from where it
started; Ctrl-C sends zeros. Everything is logged to results/joystick-*.jsonl.
"""
import argparse, json, os, sys, time
import dbus, dbus.mainloop.glib
from gi.repository import GLib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from feiyu.protocol import Parser, CmdId, CmdType, joystick, decode_gimbal_state

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
ap = argparse.ArgumentParser()
ap.add_argument("--addr", default=os.environ.get("SCORP_ADDR"), required=not os.environ.get("SCORP_ADDR"), help="gimbal Bluetooth address (or set SCORP_ADDR)")
ap.add_argument("--course", type=int, default=0)
ap.add_argument("--pitch", type=int, default=0)
ap.add_argument("--enable-roll", action="store_true")
ap.add_argument("--seconds", type=float, default=1.0)
ap.add_argument("--abort-deg", type=float, default=40.0)
ap.add_argument("--roll-to", type=float, default=None,
                help="closed loop: drive ROLL to this angle (implies --enable-roll; ignores --course)")
ap.add_argument("--speed", type=int, default=60, help="joystick value used by --roll-to")
ap.add_argument("--lead", type=float, default=8.0, help="deg of overshoot expected after stopping (measured: ~8 at speed 60)")
ap.add_argument("--go", action="store_true")
args = ap.parse_args()

if args.roll_to is not None:
    args.enable_roll = True
    if abs(args.roll_to) > 60 or not 0 < args.speed <= 120:
        sys.exit("refusing: --roll-to beyond +-60 or --speed outside 1..120")
if max(abs(args.course), abs(args.pitch)) > 120:
    sys.exit("refusing: |value| > 120 for a first test")
active = joystick(args.course, args.pitch, args.enable_roll)
print(f"active frame: {active.hex(' ')}\nzero frames:  {joystick(0, 0, args.enable_roll).hex(' ')} (x14), then {joystick(0, 0, False).hex(' ')}")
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

log = open(os.path.join(ROOT, "results", f"joystick-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"), "w")
def emit(**kw):
    kw["t"] = round(time.time(), 3); log.write(json.dumps(kw) + "\n"); log.flush()
def write(raw, label):
    tx.WriteValue(list(raw), {"type": "command"}); emit(kind="tx", label=label, hex=raw.hex())

parser = Parser()
st = {"pose": None, "at": 0.0, "start": None, "t0": None, "abort": None, "last_print": 0.0}
def on_props(iface, changed, inval, path=None):
    if iface != "org.bluez.GattCharacteristic1" or "Value" not in changed or str(path) != chars["ff02"]:
        return
    now = time.time()
    for f in parser.feed(bytes(changed["Value"])):
        emit(kind="rx", hex=f.encode().hex(), name=f.name, src=f.src, type=CmdType.NAMES.get(f.cmd_type))
        if f.cmd_id == CmdId.GIMBAL_STATE:
            p = st["pose"] = decode_gimbal_state(f.data); st["at"] = now
            if st["start"] and st["abort"] is None:
                d = {k: p[k] - st["start"][k] for k in ("yaw_deg", "roll_deg", "pitch_deg")}
                if max(abs(v) for v in d.values()) > args.abort_deg:
                    st["abort"] = f"moved > {args.abort_deg}deg: {d}"
            if st["t0"] and now - st["last_print"] >= 0.25:
                st["last_print"] = now
                print(f"  t+{now - st['t0']:4.1f}s  yaw {p['yaw_deg']:+7.2f}  roll {p['roll_deg']:+7.2f}  pitch {p['pitch_deg']:+7.2f}")
        elif f.cmd_id != CmdId.USB_CAMERA_CONNECTION_STATE:
            print(f"RX {CmdType.NAMES.get(f.cmd_type)} {f.name}({f.cmd_id}) src={f.src} data={f.data.hex(' ')}")

bus.add_signal_receiver(on_props, dbus_interface="org.freedesktop.DBus.Properties",
                        signal_name="PropertiesChanged", path_keyword="path")
rx.StartNotify()
ctx = GLib.MainContext.default()
def pump(seconds):
    end = time.time() + seconds
    while time.time() < end:
        ctx.iteration(False); time.sleep(0.005)

def stop_sequence():
    """The app's ending: zeros every 30 ms for 1 s; roll_enable stays on for the first 14."""
    for i in range(34):
        write(joystick(0, 0, args.enable_roll and i < 14), "zero")
        pump(0.03)

try:
    pump(1.0)
    if st["pose"] is None or time.time() - st["at"] > 1.5:
        sys.exit("not sending: no fresh GIMBAL_STATE")
    st["start"] = dict(st["pose"]); b = st["pose"]; emit(kind="before", pose=b)
    print(f"before: yaw {b['yaw_deg']:+.2f} roll {b['roll_deg']:+.2f} pitch {b['pitch_deg']:+.2f} follow {b['follow_mode']}")
    st["t0"] = time.time(); n = 0
    if args.roll_to is None:
        while time.time() - st["t0"] < args.seconds and st["abort"] is None:
            write(active, "active"); n += 1; pump(0.03)
    else:
        # +course rolls LEFT (roll angle decreases), measured. Stop `lead` degrees early.
        limit = max(args.seconds, 6.0)
        while time.time() - st["t0"] < limit and st["abort"] is None:
            if time.time() - st["at"] > 0.6:
                st["abort"] = "telemetry stale"; break
            err = args.roll_to - st["pose"]["roll_deg"]
            if abs(err) <= args.lead:
                break
            write(joystick(-args.speed if err > 0 else args.speed, 0, True), "active"); n += 1; pump(0.03)
    print(f"stopping after {n} active frames" + (f"  ABORT: {st['abort']}" if st["abort"] else ""))
    stop_sequence()
    pump(1.5)
except KeyboardInterrupt:
    print("interrupted: zeros"); stop_sequence()
finally:
    try: rx.StopNotify()
    except dbus.DBusException: pass

a, b = st["pose"], st["start"]
print(f"after:  yaw {a['yaw_deg']:+.2f} roll {a['roll_deg']:+.2f} pitch {a['pitch_deg']:+.2f}   "
      f"(change: yaw {a['yaw_deg']-b['yaw_deg']:+.2f} roll {a['roll_deg']-b['roll_deg']:+.2f} pitch {a['pitch_deg']-b['pitch_deg']:+.2f})")
emit(kind="result", pose=a, abort=st["abort"]); print("log:", log.name)
