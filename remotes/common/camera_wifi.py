"""Put this PC back on the camera's Wi-Fi Direct network after it drops, through NetworkManager (`nmcli`).

When the ZV-E10's access point goes away (the PC Remote screen timed out, the body slept, a moment out of range),
NetworkManager falls back to another saved network such as the home Wi-Fi, and it does not switch back by itself
when the camera returns. `rejoin()` brings the camera's network back up from a SAVED profile: one whose name looks
like the camera's SSID (`DIRECT-xxxx:Figaro|ZV-E10`) and whose network is beaconing right now. The password comes
from the profile, so a camera network must have been joined once before
(`../zve10-camera/tools/wifi_hold.sh join PASSWORD`, or the GNOME Wi-Fi menu).

The camera's SSID can change (three are saved here), so every saved one is a candidate and the strongest visible one
wins. Joining takes the Wi-Fi card off the other network: this host has a single managed interface.
"""
import re
import subprocess

CAMERA_SSID = re.compile(r"^DIRECT-.*ZV-E10$")
WIFI = "802-11-wireless"


def _fields(line):
    """One `nmcli -t` line as fields: colons inside a value are escaped as `\\:`, which a plain split would cut."""
    return [f.replace("\\:", ":").replace("\\\\", "\\") for f in re.split(r"(?<!\\):", line)]


def _nmcli(*args, timeout=20):
    r = subprocess.run(["nmcli", "-t", *args], capture_output=True, text=True, timeout=timeout)
    return r.returncode, [_fields(line) for line in r.stdout.splitlines() if line], r.stderr.strip()


def saved_profiles():
    """{name: uuid} of the saved camera networks."""
    _, rows, _ = _nmcli("-f", "NAME,UUID,TYPE", "connection", "show")
    return {name: uuid for name, uuid, kind in rows if kind == WIFI and CAMERA_SSID.match(name)}


def active_camera():
    """The camera profile this PC is on now, or None."""
    _, rows, _ = _nmcli("-f", "NAME,TYPE", "connection", "show", "--active")
    return next((name for name, kind in rows if kind == WIFI and CAMERA_SSID.match(name)), None)


def visible():
    """SSIDs in range, strongest first (asks the card for a fresh scan, which takes a few seconds)."""
    _, rows, _ = _nmcli("-f", "SSID,SIGNAL", "device", "wifi", "list", "--rescan", "yes", timeout=30)
    rows = [(ssid, int(sig) if sig.isdigit() else 0) for ssid, sig in rows if ssid]
    return [ssid for ssid, _ in sorted(rows, key=lambda r: -r[1])]


def rejoin(force=False):
    """Bring a saved camera network up if this PC is not on one. Returns (joined, message for the status line).
    Already on a camera network: nothing to do unless `force` (the association can outlive the camera's AP)."""
    try:
        current = active_camera()
        if current and not force:
            return False, f"on {current}"
        saved = saved_profiles()
        if not saved:
            return False, "no saved camera Wi-Fi (join it once: zve10-camera/tools/wifi_hold.sh join PASSWORD)"
        for ssid in visible():
            if ssid in saved:
                rc, _, err = _nmcli("connection", "up", "uuid", saved[ssid], timeout=45)
                if rc == 0:
                    return True, f"joined {ssid}"
                return False, f"could not join {ssid}: {err or f'nmcli exit {rc}'}"
        return False, "camera Wi-Fi not in range (PC Remote screen open on the camera?)"
    except FileNotFoundError:
        return False, "nmcli not found: cannot rejoin the camera's Wi-Fi"
    except subprocess.TimeoutExpired:
        return False, "nmcli timed out"
