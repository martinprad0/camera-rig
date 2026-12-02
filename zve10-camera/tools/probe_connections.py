#!/usr/bin/env python3
"""Try every way this camera can be connected to a PC, and report what works.

The ZV-E10 offers several mutually exclusive PC connections, and which ones are
even possible depends on a menu setting you cannot read from the host. This
walks all of them, says which is active, which are merely available, and why
the others are not -- so a failure points at the menu rather than at the code.

    USB, PC Remote        PTP control: properties, shutter, liveview
    USB, Mass Storage     the card as a disk
    USB, MTP              the card as media objects
    USB, USB Streaming    UVC webcam, no control at all
    Wi-Fi, Access Point   PTP/IP over your router
    Wi-Fi, Direct         PTP/IP over the camera's own AP

Everything here is READ ONLY. It opens sessions, reads properties and pulls at
most one liveview frame. It never writes a property, never trips the shutter and
never touches storage.

Notes earned the hard way, all encoded below:
  * libgphoto2 has no Sony PTP/IP entry, so the wireless test uses our own
    client in tools/ptpip/ rather than gphoto2.
  * `nmcli -t` escapes colons in BSSIDs, so the Wi-Fi Direct scan reads the
    kernel scan table instead.
  * gvfsd-gphoto2 will claim the PTP interface and make USB look broken.
  * Reading 0xd2dd crashes libgphoto2 once zoom is enabled, so the USB probe
    never walks the whole config tree.
"""

import argparse
import glob
import os
import re
import socket
import subprocess
import sys
import time

SONY_VID = "054c"
PTPIP_PORT = 15740
DIRECT_MAC_PREFIX = "10:68:34"          # this body's adapter prefix

USB_CLASSES = {
    "01": "Audio (UAC) - accompanies USB Streaming",
    "06": "Imaging (PTP/MTP) - PC Remote or MTP",
    "08": "Mass Storage - the card as a disk",
    "0e": "Video (UVC) - USB Streaming",
    "ff": "Vendor specific",
}
OK, NO, WARN = "WORKS", "no", "??"


def run(cmd, timeout=15):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.stdout
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
        return ""


def head(title):
    print(f"\n=== {title} ===")


# --------------------------------------------------------------------------
def usb_devices():
    """Every Sony device on the bus, with its interface classes."""
    found = []
    for path in sorted(glob.glob("/sys/bus/usb/devices/*/")):
        try:
            with open(os.path.join(path, "idVendor")) as fh:
                if fh.read().strip() != SONY_VID:
                    continue
            def read(name):
                try:
                    with open(os.path.join(path, name)) as fh:
                        return fh.read().strip()
                except OSError:
                    return "?"
            ifaces = []
            for i in sorted(glob.glob(os.path.join(path, "*:*/"))):
                try:
                    with open(os.path.join(i, "bInterfaceClass")) as fh:
                        cls = fh.read().strip()
                except OSError:
                    continue
                driver = os.path.basename(
                    os.path.realpath(os.path.join(i, "driver"))) \
                    if os.path.exists(os.path.join(i, "driver")) else "-"
                ifaces.append((cls, driver))
            found.append({"path": path, "product": read("product"),
                          "pid": read("idProduct"), "ifaces": ifaces})
        except OSError:
            continue
    return found


def probe_usb_layer():
    head("USB layer")
    devs = usb_devices()
    if not devs:
        print("  no Sony device on the USB bus")
        print("  -> check the cable, and that the camera is powered on")
        return None
    for d in devs:
        print(f"  {d['product']}  {SONY_VID}:{d['pid']}  at {d['path'].rstrip('/').split('/')[-1]}")
        for cls, driver in d["ifaces"]:
            print(f"     interface class {cls}  {USB_CLASSES.get(cls, 'unknown')}"
                  f"   driver={driver}")
    classes = {c for d in devs for c, _ in d["ifaces"]}
    if "06" in classes:
        print("\n  mode: PTP/imaging. Either PC Remote or MTP.")
    elif "0e" in classes:
        print("\n  mode: USB Streaming (UVC). Control is unavailable in this mode.")
    elif "08" in classes:
        print("\n  mode: Mass Storage. Control is unavailable in this mode.")
    return devs


def probe_interference():
    head("interference")
    out = run(["pgrep", "-a", "gvfsd-gphoto2"])
    if out.strip():
        print("  gvfsd-gphoto2 IS RUNNING and will hold the PTP interface:")
        print("   ", out.strip().splitlines()[0])
        print("  -> close any file manager window showing the camera, or")
        print("     kill that process, then retry")
        return True
    print("  no gvfsd-gphoto2 holding the interface")
    return False


# --------------------------------------------------------------------------
def probe_usb_ptp():
    head("USB, PC Remote (PTP via libgphoto2)")
    try:
        import gphoto2 as gp
    except ImportError:
        print("  python-gphoto2 is not importable here")
        return NO
    cams = gp.Camera.autodetect()
    # Indexed access: iterating a CameraList is deprecated in python-gphoto2.
    entries = [(cams.get_name(i), cams.get_value(i)) for i in range(len(cams))]
    if not entries:
        print("  libgphoto2 sees no camera")
        print("  -> if USB shows an imaging interface, the camera may be in MTP;")
        print("     set USB Connection = PC Remote on the body")
        return NO
    for model, port in entries:
        print(f"  detected: {model!r} on {port}")
    model, port = entries[0]
    camera = gp.Camera()
    pil = gp.PortInfoList(); pil.load()
    camera.set_port_info(pil.get_info(pil.lookup_path(port)))
    try:
        t0 = time.perf_counter()
        camera.init()
        print(f"  init: ok ({(time.perf_counter()-t0)*1000:.0f} ms)")
    except gp.GPhoto2Error as e:
        print(f"  init FAILED: {e}")
        print("  -> usually gvfs holding the device, or the camera is in MTP mode")
        return NO
    try:
        ab = camera.get_abilities()
        ops = []
        if ab.operations & gp.GP_OPERATION_CAPTURE_IMAGE: ops.append("capture image")
        if ab.operations & gp.GP_OPERATION_CAPTURE_PREVIEW: ops.append("liveview")
        if ab.operations & gp.GP_OPERATION_TRIGGER_CAPTURE: ops.append("trigger capture")
        if ab.operations & gp.GP_OPERATION_CONFIG: ops.append("config")
        print(f"  abilities: {', '.join(ops) if ops else '(none)'}")

        t0 = time.perf_counter()
        cfg = camera.get_config()          # ONE read: repeated full reads segfault
        n = [0]
        def count(w):
            n[0] += 1
            for i in range(w.count_children()):
                count(w.get_child(i))
        count(cfg)
        print(f"  config tree: {n[0]} nodes ({(time.perf_counter()-t0)*1000:.0f} ms)")

        try:
            t0 = time.perf_counter()
            data = camera.capture_preview().get_data_and_size()
            blob = bytes(memoryview(data))
            ms = (time.perf_counter() - t0) * 1000
            print(f"  liveview: {len(blob)} bytes in {ms:.0f} ms")
        except gp.GPhoto2Error as e:
            print(f"  liveview: unavailable ({e})")

        try:
            storage = camera.get_storageinfo()
            print(f"  storage: {len(storage)} volume(s)")
        except gp.GPhoto2Error as e:
            print(f"  storage: none ({e})  <- expected in PC Remote")
        return OK
    finally:
        camera.exit()


def probe_usb_storage():
    head("USB, Mass Storage / MTP")
    mounts = run(["findmnt", "-rn", "-o", "TARGET,SOURCE,FSTYPE"])
    hits = [l for l in mounts.splitlines()
            if re.match(r"^/(run/)?media/|^/mnt/", l.split(" ")[0])]
    if hits:
        for h in hits:
            print(f"  mounted volume: {h}")
    else:
        print("  no removable volume mounted")
    # Only camera-ish gvfs mounts: an SMB or network share is not the camera.
    gvfs = [g for g in glob.glob(os.path.expanduser("~/.gvfs/*")) +
            glob.glob(f"/run/user/{os.getuid()}/gvfs/*")
            if "gphoto2" in g or "mtp" in g]
    if gvfs:
        for g in gvfs:
            print(f"  gvfs mount: {g}")
    else:
        print("  no gvfs camera mount")
    classes = {c for d in usb_devices() for c, _ in d["ifaces"]}
    if "08" in classes:
        return OK
    print("  -> set USB Connection = Mass Storage on the body to use this")
    return NO


def probe_uvc():
    head("USB Streaming (UVC)")
    sony_nodes = []
    for node in sorted(glob.glob("/sys/class/video4linux/video*")):
        real = os.path.realpath(node)
        vid = None
        probe = real
        for _ in range(8):
            probe = os.path.dirname(probe)
            cand = os.path.join(probe, "idVendor")
            if os.path.exists(cand):
                with open(cand) as fh:
                    vid = fh.read().strip()
                break
        try:
            with open(os.path.join(node, "name")) as fh:
                nm = fh.read().strip()
        except OSError:
            nm = "?"
        dev = "/dev/" + os.path.basename(node)
        if vid == SONY_VID:
            sony_nodes.append(dev)
            print(f"  {dev}: {nm}   <- the camera")
        else:
            print(f"  {dev}: {nm}   (not the camera)")
    if not sony_nodes:
        print("  the camera exposes no video node")
        print("  -> set USB Connection = USB Streaming on the body to use this")
        return NO
    for dev in sony_nodes:
        out = run(["v4l2-ctl", "-d", dev, "--list-formats-ext"])
        print(out.strip()[:900] or "  (v4l2-ctl unavailable)")
    return OK


# --------------------------------------------------------------------------
def tcp_open(ip, port=PTPIP_PORT, timeout=1.0):
    s = socket.socket(); s.settimeout(timeout)
    try:
        s.connect((ip, port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def probe_wifi_ap():
    head("Wi-Fi, Access Point (PTP/IP over your router)")
    out = run(["ip", "-4", "route"])
    subnet = None
    for line in out.splitlines():
        m = re.match(r"^(\d+\.\d+\.\d+)\.\d+/\d+ dev (\S+)", line)
        if m and "default" not in line:
            subnet = m.group(1)
            break
    if not subnet:
        print("  no IPv4 subnet found")
        return NO
    print(f"  scanning {subnet}.0/24 for port {PTPIP_PORT} ...")
    import concurrent.futures as cf
    hits = []
    with cf.ThreadPoolExecutor(max_workers=128) as ex:
        futs = {ex.submit(tcp_open, f"{subnet}.{i}"): i for i in range(1, 255)}
        for f in cf.as_completed(futs):
            if f.result():
                hits.append(f"{subnet}.{futs[f]}")
    if not hits:
        print("  nothing on the LAN is listening on 15740")
        print("  -> on the body: PC Remote = On, Cnct Method = Wi-Fi Access Point")
        return NO
    for ip in hits:
        print(f"  camera candidate: {ip}")
    return ptpip_handshake(hits[0])


def probe_wifi_direct():
    head("Wi-Fi Direct (the camera's own access point)")
    link = run(["iw", "dev", "wlo1", "link"])
    if "DIRECT-" in link:
        for l in link.splitlines():
            if "SSID" in l:
                print(f"  already joined:{l.split(':',1)[1]}")
        gw = ""
        for l in run(["ip", "route"]).splitlines():
            if l.startswith("default via") and "wlo1" in l:
                gw = l.split()[2]
        if gw and tcp_open(gw):
            print(f"  camera at {gw}, port {PTPIP_PORT} open")
            return ptpip_handshake(gw)
        print("  joined, but nothing is listening on 15740")
        return WARN
    run(["nmcli", "device", "wifi", "rescan"])
    time.sleep(3)
    scan = run(["iw", "dev", "wlo1", "scan", "dump"], timeout=20)
    ssid, want = None, False
    for line in scan.splitlines():
        if line.startswith("BSS "):
            want = DIRECT_MAC_PREFIX in line
        elif want and line.strip().startswith("SSID: "):
            ssid = line.strip()[6:]
            break
    if ssid:
        print(f"  the camera is beaconing: {ssid!r}")
        print("  -> join it to test:  tools/wifi_hold.sh join PASSWORD")
        return WARN
    print("  no beacon from the camera")
    print("  -> on the body: PC Remote = On, Cnct Method = Wi-Fi Direct,")
    print("     and STAY on that screen (the AP stops when it times out)")
    return NO


def ptpip_handshake(ip):
    """Full PTP/IP + Sony vendor handshake, read only."""
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                    "ptpip"))
    try:
        import itertools
        from client import (OP_CLOSE_SESSION, OP_OPEN_SESSION, connect_command,
                            connect_event, identity, operation, sony_handshake)
        from control import read_props
    except ImportError as e:
        print(f"  cannot import the PTP/IP client: {e}")
        return WARN
    counter = itertools.count(1)
    guid, name, _ = identity()
    try:
        sock, conn = connect_command(ip, guid, name, 20.0)
    except Exception as e:
        print(f"  handshake FAILED: {e}")
        print("  -> an unpaired GUID is rejected; pair with tools/ptpip/wait_pair.py")
        return NO
    try:
        evt = connect_event(ip, conn, 20.0)
        operation(sock, OP_OPEN_SESSION, params=(1,), txn=0)
        sony_handshake(sock, counter)
        props = read_props(sock, operation, counter)
        print(f"  vendor handshake ok, {len(props)} properties readable")
        operation(sock, OP_CLOSE_SESSION, txn=next(counter))
        evt.close()
        return OK
    except Exception as e:
        print(f"  session FAILED: {e}")
        print("  -> a session left open by a killed client blocks new ones;")
        print("     wait a minute or toggle PC Remote on the body")
        return WARN
    finally:
        sock.close()


# --------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--skip-wifi", action="store_true",
                    help="only probe the USB paths (much faster)")
    args = ap.parse_args()

    print("ZV-E10 connection probe — read only, nothing is written to the camera")
    results = {}
    devs = probe_usb_layer()
    busy = probe_interference()
    classes = {c for d in (devs or []) for c, _ in d["ifaces"]}

    results["USB PC Remote (PTP)"] = probe_usb_ptp() if "06" in classes and not busy \
        else (NO if "06" not in classes else WARN)
    results["USB Mass Storage / MTP"] = probe_usb_storage()
    results["USB Streaming (UVC)"] = probe_uvc()
    if args.skip_wifi:
        results["Wi-Fi Access Point"] = "skipped"
        results["Wi-Fi Direct"] = "skipped"
    else:
        results["Wi-Fi Access Point"] = probe_wifi_ap()
        results["Wi-Fi Direct"] = probe_wifi_direct()

    head("summary")
    width = max(len(k) for k in results)
    for name, verdict in results.items():
        mark = {OK: "[ok]  ", NO: "[--]  ", WARN: "[??]  "}.get(verdict, "[..]  ")
        print(f"  {mark}{name.ljust(width)}  {verdict}")
    print("\n  USB Streaming and PC Remote are mutually exclusive, and so are")
    print("  the USB and Wi-Fi forms of PC Remote: only one can be active.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
