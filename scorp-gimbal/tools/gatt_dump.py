#!/usr/bin/env python3
"""Print the gimbal's GATT table as BlueZ has already resolved it.

Read-only and passive: it asks the BlueZ object manager over D-Bus what it
cached, and sends nothing to the device. Needs `dbus-python` (host 3.14 has it).
"""
import json, os, sys, dbus

ADDR = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("SCORP_ADDR") or sys.exit("usage: gatt_dump.py ADDR  (or set SCORP_ADDR)")
base = "/org/bluez/hci0/dev_" + ADDR.replace(":", "_")

om = dbus.Interface(dbus.SystemBus().get_object("org.bluez", "/"),
                    "org.freedesktop.DBus.ObjectManager")
out = []
for path, ifs in sorted(om.GetManagedObjects().items(), key=lambda kv: str(kv[0])):
    path = str(path)
    if not path.startswith(base + "/"):
        continue
    rel = path[len(base):]
    if "org.bluez.GattService1" in ifs:
        s = ifs["org.bluez.GattService1"]
        out.append({"kind": "service", "path": rel, "uuid": str(s["UUID"])})
    if "org.bluez.GattCharacteristic1" in ifs:
        c = ifs["org.bluez.GattCharacteristic1"]
        out.append({"kind": "char", "path": rel, "uuid": str(c["UUID"]),
                    "flags": [str(f) for f in c["Flags"]]})
    if "org.bluez.GattDescriptor1" in ifs:
        d = ifs["org.bluez.GattDescriptor1"]
        out.append({"kind": "desc", "path": rel, "uuid": str(d["UUID"])})

if "--json" in sys.argv:
    print(json.dumps(out, indent=1))
else:
    for e in out:
        ind = {"service": "", "char": "  ", "desc": "    "}[e["kind"]]
        print(f"{ind}{e['kind']:7} {e['path']:38} {e['uuid']} {' '.join(e.get('flags', []))}")
