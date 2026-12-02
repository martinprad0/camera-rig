#!/usr/bin/env bash
# Measure transport C over Wi-Fi Direct, then put the home network back.
#
# This host has one Wi-Fi radio and its driver allows a single `managed`
# interface (`#{ managed } <= 1` in `iw phy phy0 info`), so joining the camera's
# own access point means LEAVING the home network for the duration. It is
# restored on exit, including on Ctrl-C or error, by the trap below.
#
# Two things make a plain `nmcli connect` unreliable here, both observed on this
# body: the Direct AP beacons only while the camera sits on its PC Remote
# connection screen and stops when that times out, and each new session rotates
# BOTH the SSID suffix (mAZ0, LzE1, ...) and the channel (seen on 1 and on 11).
# So this waits, matching on the MAC prefix rather than the SSID, and connects
# within a few seconds of a beacon appearing.
#
# Usage:
#   tools/wifi_direct.sh                       measure the current association
#   tools/wifi_direct.sh --wait 6 PASSWORD     wait up to 6 min for the camera
set -uo pipefail

PROJECT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MAC_PREFIX="${CAMERA_MAC_PREFIX:-10:68:34}"          # this body: d8:10:68:34:xx:xx / da:10:68:34:xx:xx
HOME_SSID="${HOME_SSID:-$(nmcli -t -f NAME,TYPE connection show --active | grep -m1 ":802-11-wireless$" | cut -d: -f1)}"   # the network to go back to
LABEL="wifi-direct"
WAIT_MIN=0
PASSWORD=""
JOINED=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --wait)  WAIT_MIN="$2"; PASSWORD="${3:-}"; shift 3 ;;
    --label) LABEL="$2"; shift 2 ;;
    --mac)   MAC_PREFIX="$2"; shift 2 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

restore() {
  if [[ $JOINED -eq 1 ]]; then
    echo
    echo "==> restoring $HOME_SSID"
    nmcli connection up id "$HOME_SSID" >/dev/null 2>&1 \
      || nmcli device wifi connect "$HOME_SSID" >/dev/null 2>&1
    sleep 2
    iw dev wlo1 link | sed -n '2p'
  fi
}
trap restore EXIT

unescape() { sed 's/\\:/\x01/g' | cut -d: -f"$1" | sed 's/\x01/:/g'; }

if [[ "$WAIT_MIN" != "0" ]]; then
  echo "==> waiting up to $WAIT_MIN min for the camera's Direct AP"
  echo "    On the camera: PC Remote Function -> PC Remote On,"
  echo "    Cnct Method = Wi-Fi Direct, and LEAVE that screen up."
  deadline=$(( $(date +%s) + WAIT_MIN * 60 ))
  while [[ $(date +%s) -lt $deadline ]]; do
    nmcli device wifi rescan >/dev/null 2>&1
    sleep 3
    # Read the KERNEL scan table, not nmcli's. `nmcli -t` escapes every colon in
    # a BSSID as "\:", so a plain MAC-prefix grep against its output can never
    # match -- a bug that made this loop report silence for a hundred scans while
    # `iw dev wlo1 scan dump` could see the camera perfectly well.
    line="$(iw dev wlo1 scan dump 2>/dev/null | awk -v pfx="$MAC_PREFIX" '
        /^BSS /              { mac=$2; sub(/\(.*/,"",mac); want=(index(mac,pfx)>0) }
        want && /^\tfreq:/   { freq=$2 }
        want && /^\tsignal:/ { sig=$2 }
        want && /^\tSSID: /  { s=$0; sub(/^\tSSID: /,"",s);
                               print s "\t" freq "\t" sig; exit }')"
    [[ -z "$line" ]] && { printf '.'; continue; }
    ssid="$(echo "$line" | cut -f1)"
    chan="$(echo "$line" | cut -f2)"
    sig="$(echo "$line" | cut -f3)"
    echo
    echo "==> beacon: '$ssid' freq ${chan}MHz signal ${sig}dBm -- joining"
    if nmcli device wifi connect "$ssid" password "$PASSWORD" >/dev/null 2>&1; then
      cur="$(iw dev wlo1 link | awk '/SSID:/{print $2}')"
      if [[ -n "$cur" && "$cur" != "$HOME_SSID" ]]; then
        JOINED=1
        echo "==> joined $cur"
        break
      fi
    fi
    echo "    join failed (wrong password, or the beacon went away again)"
    nmcli connection delete "$ssid" >/dev/null 2>&1
  done
  if [[ $JOINED -eq 0 ]]; then
    echo; echo "==> never got on; the AP never beaconed or the password is wrong"
    exit 1
  fi
fi

echo
echo "==> association"
iw dev wlo1 link | sed -n '1,8p'

# In Direct mode the camera IS the access point, so it is the default gateway.
CAM_IP="$(ip route | awk '/default via/ && /wlo1/ {print $3; exit}')"
if [[ -z "$CAM_IP" ]]; then
  CAM_IP="$(ip -4 addr show wlo1 | awk '/inet /{split($2,a,"."); print a[1]"."a[2]"."a[3]".1"; exit}')"
fi
echo "==> camera at $CAM_IP"

echo "==> PTP/IP port check"
for i in 1 2 3 4 5; do
  if timeout 5 bash -c "</dev/tcp/$CAM_IP/15740" 2>/dev/null; then
    echo "    open"; break
  fi
  echo "    not open yet (attempt $i)"; sleep 3
  [[ $i -eq 5 ]] && { echo "    port 15740 never opened on $CAM_IP" >&2; exit 1; }
done

cd "$PROJECT"
toolbox run -c python python3.11 tools/ptpip/measure.py "$CAM_IP" --label "$LABEL"
