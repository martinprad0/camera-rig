#!/usr/bin/env bash
# First contact over USB. Run with the camera ON and
#   MENU -> Setup -> USB Connection -> PC Remote
#
# Writes everything to results/probe-usb-<timestamp>.txt as well as stdout.
# Safe: reads only. It takes no picture and changes no camera setting.
set -uo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="$ROOT/results/probe-usb-$(date +%Y%m%d-%H%M%S).txt"
mkdir -p "$ROOT/results"

# gphoto2 and python3.11 live in the `python` toolbox; lsusb/gio are host-side.
g() { toolbox run -c python gphoto2 "$@"; }
py() { toolbox run -c python python3.11 "$@"; }

{
echo "### probe-usb $(date -Is)"
echo
echo "## host"
uname -r
rpm -q libgphoto2 2>/dev/null
toolbox run -c python bash -lc 'gphoto2 --version | head -2'
py -c 'import sys, gphoto2; print("python", sys.version.split()[0], "python-gphoto2", gphoto2.__version__)'
echo

echo "## release GVFS's claim on the camera"
# GNOME's volume monitors grab the PTP interface and gphoto2 then cannot
# claim it. This is the single most common reason a probe "finds no camera".
gio mount -s gphoto2 2>&1 | sed 's/^/  /' || true
pkill -f gvfsd-gphoto2 2>/dev/null && echo "  killed gvfsd-gphoto2" || echo "  gvfsd-gphoto2 not running"
sleep 1
echo

echo "## USB, as the host sees it"
lsusb | grep -i sony || echo "  NO SONY DEVICE ON THE BUS - camera off, asleep, or cable is charge-only"
echo
lsusb -v -d 054c: 2>/dev/null | grep -E "idVendor|idProduct|bcdUSB|iProduct|bInterfaceClass|bmAttributes|MaxPower|wMaxPacketSize" | sed 's/^/  /'
echo "  (bcdUSB tells you the negotiated speed ceiling; ZV-E10 is USB 2.0)"
echo

echo "## does gphoto2 see it"
g --auto-detect
echo

echo "## what the body admits to"
echo "--- summary (look for 'Capture' in Device Capabilities) ---"
g --summary 2>&1 | sed 's/^/  /'
echo
echo "--- abilities ---"
g --abilities 2>&1 | sed 's/^/  /'
echo

echo "## every settable property"
echo "(this is the real answer to 'what can we command over USB')"
g --list-all-config 2>&1 | sed 's/^/  /'
} 2>&1 | tee "$OUT"

echo
echo "saved: $OUT"
echo
echo "If --auto-detect found nothing but lsusb shows the camera, the USB mode is"
echo "wrong: Mass Storage and MTP do not expose the PTP control interface."
