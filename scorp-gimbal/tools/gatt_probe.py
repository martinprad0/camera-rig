#!/usr/bin/env python3
"""Passive probe of the gimbal over BlueZ: read what is readable, then listen.

  1. ReadValue on every characteristic flagged `read` (GAP, HID report map,
     HID reports, PnP-style values). Reads are what any host does on connect.
  2. StartNotify on every `notify` characteristic and log what arrives for
     --listen seconds, with timestamps.

It NEVER writes to a characteristic. The write side (ff01) is deliberately
out of scope here; see docs/02-findings.md before adding any.

Host python3 (3.14) with dbus-python + PyGObject, both already present, so
this needs no install. Output goes to results/ as JSON-lines plus a summary.

    python3 tools/gatt_probe.py --listen 20
    python3 tools/gatt_probe.py --no-notify        # reads only
"""
import argparse, json, os, sys, time
import dbus, dbus.mainloop.glib
from gi.repository import GLib

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
ap = argparse.ArgumentParser()
ap.add_argument("--addr", default=os.environ.get("SCORP_ADDR"), required=not os.environ.get("SCORP_ADDR"), help="gimbal Bluetooth address (or set SCORP_ADDR)")
ap.add_argument("--listen", type=float, default=15.0, help="seconds to listen")
ap.add_argument("--no-notify", action="store_true")
ap.add_argument("--no-read", action="store_true")
args = ap.parse_args()

dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
bus = dbus.SystemBus()
base = "/org/bluez/hci0/dev_" + args.addr.replace(":", "_")
om = dbus.Interface(bus.get_object("org.bluez", "/"), "org.freedesktop.DBus.ObjectManager")
objs = om.GetManagedObjects()

dev = objs.get(dbus.ObjectPath(base), {}).get("org.bluez.Device1")
if not dev or not dev["Connected"]:
    sys.exit(f"{args.addr} is not connected (bluetoothctl connect {args.addr})")

chars = {}  # path -> (uuid, flags, service_uuid)
for p, i in objs.items():
    p = str(p)
    if p.startswith(base + "/") and "org.bluez.GattCharacteristic1" in i:
        c = i["org.bluez.GattCharacteristic1"]
        svc = objs[c["Service"]]["org.bluez.GattService1"]["UUID"]
        chars[p] = (str(c["UUID"]), [str(f) for f in c["Flags"]], str(svc))

stamp = time.strftime("%Y%m%d-%H%M%S")
log = open(os.path.join(ROOT, "results", f"gatt-probe-{stamp}.jsonl"), "w")
def emit(**kw):
    kw["t"] = round(time.time(), 3)
    log.write(json.dumps(kw) + "\n"); log.flush()

emit(kind="device", name=str(dev.get("Name")), addr=args.addr, address_type=str(dev.get("AddressType", "")),
     appearance=int(dev.get("Appearance", 0)), uuids=[str(u) for u in dev.get("UUIDs", [])],
     rssi=int(dev["RSSI"]) if "RSSI" in dev else None)

def short(b): return bytes(b).hex(" ")

if not args.no_read:
    for path, (uuid, flags, svc) in sorted(chars.items()):
        if "read" not in flags:
            continue
        try:
            ch = dbus.Interface(bus.get_object("org.bluez", path), "org.bluez.GattCharacteristic1")
            v = bytes(ch.ReadValue({}))
            emit(kind="read", path=path[len(base):], uuid=uuid, service=svc, hex=v.hex(),
                 ascii=v.decode("ascii", "replace") if all(32 <= x < 127 for x in v) else None)
            print(f"read   {path[len(base):]:28} {uuid[4:8]} {len(v):3}B  {short(v)[:96]}")
        except dbus.DBusException as e:
            emit(kind="read_error", path=path[len(base):], uuid=uuid, err=e.get_dbus_message())
            print(f"read   {path[len(base):]:28} {uuid[4:8]} ERR {e.get_dbus_message()}")

counts = {}
def on_props(iface, changed, invalidated, path=None):
    if iface != "org.bluez.GattCharacteristic1" or "Value" not in changed:
        return
    v = bytes(changed["Value"]); path = str(path)
    uuid = chars.get(path, ("?",))[0]
    counts[uuid] = counts.get(uuid, 0) + 1
    emit(kind="notify", path=path[len(base):], uuid=uuid, hex=v.hex())
    print(f"notify {path[len(base):]:28} {uuid[4:8]} {len(v):3}B  {short(v)}")

if not args.no_notify:
    bus.add_signal_receiver(on_props, dbus_interface="org.freedesktop.DBus.Properties",
                            signal_name="PropertiesChanged", path_keyword="path")
    for path, (uuid, flags, svc) in sorted(chars.items()):
        if "notify" in flags or "indicate" in flags:
            try:
                dbus.Interface(bus.get_object("org.bluez", path), "org.bluez.GattCharacteristic1").StartNotify()
                print(f"start  {path[len(base):]:28} {uuid[4:8]}")
            except dbus.DBusException as e:
                print(f"start  {path[len(base):]:28} {uuid[4:8]} ERR {e.get_dbus_message()}")
    print(f"listening {args.listen:.0f}s — touch the gimbal controls now; nothing is sent from here")
    loop = GLib.MainLoop()
    GLib.timeout_add(int(args.listen * 1000), loop.quit)
    try:
        loop.run()
    except KeyboardInterrupt:
        pass
    for path, (uuid, flags, svc) in chars.items():
        if "notify" in flags or "indicate" in flags:
            try:
                dbus.Interface(bus.get_object("org.bluez", path), "org.bluez.GattCharacteristic1").StopNotify()
            except dbus.DBusException:
                pass
    print("notifications received per characteristic:", counts or "none")
    emit(kind="summary", counts=counts)
print("log:", log.name)
