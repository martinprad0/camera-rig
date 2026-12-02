#!/usr/bin/env bash
# Join the camera's Wi-Fi Direct AP and STAY there, or go back home again.
#
# `wifi_direct.sh` restores the home network on exit, which is right for a
# one-shot measurement but wrong when several probes must run against one
# association. Use:
#     tools/wifi_hold.sh join PASSWORD    join and stay
#     tools/wifi_hold.sh status           where are we
#     tools/wifi_hold.sh restore          back to the home network
#
# ALWAYS run `restore` when finished: this host allows a single `managed`
# interface, so while joined there is no route off the camera's network.
set -uo pipefail
MAC_PREFIX="${CAMERA_MAC_PREFIX:-10:68:34}"
HOME_SSID="${HOME_SSID:-$(nmcli -t -f NAME,TYPE connection show --active | grep -m1 ":802-11-wireless$" | cut -d: -f1)}"   # the network to go back to

find_ap() {
  nmcli device wifi rescan >/dev/null 2>&1
  sleep 3
  # Kernel scan table, not nmcli: `nmcli -t` escapes BSSID colons as "\:", so a
  # MAC-prefix match against its output silently never fires.
  iw dev wlo1 scan dump 2>/dev/null | awk -v pfx="$MAC_PREFIX" '
    /^BSS /              { mac=$2; sub(/\(.*/,"",mac); want=(index(mac,pfx)>0) }
    want && /^\tfreq:/   { freq=$2 }
    want && /^\tsignal:/ { sig=$2 }
    want && /^\tSSID: /  { s=$0; sub(/^\tSSID: /,"",s); print s "\t" freq "\t" sig; exit }'
}

case "${1:-status}" in
  join)
    PASS="${2:?password required}"
    for attempt in $(seq 1 20); do
      line="$(find_ap)"
      if [[ -z "$line" ]]; then echo "[$attempt] no beacon"; continue; fi
      ssid="$(echo "$line" | cut -f1)"
      echo "[$attempt] beacon '$ssid' $(echo "$line" | cut -f2)MHz $(echo "$line" | cut -f3)dBm"
      if nmcli device wifi connect "$ssid" password "$PASS" >/dev/null 2>&1; then
        cur="$(iw dev wlo1 link | awk '/SSID:/{print $2}')"
        if [[ -n "$cur" && "$cur" != "$HOME_SSID" ]]; then
          echo "joined $cur"
          ip route | awk '/default via/ && /wlo1/ {print "camera at " $3}'
          exit 0
        fi
      fi
      nmcli connection delete "$ssid" >/dev/null 2>&1
    done
    echo "could not join"; exit 1 ;;
  status)
    iw dev wlo1 link | sed -n '1,6p'
    ip route | awk '/default via/ && /wlo1/ {print "gateway " $3}' ;;
  restore)
    nmcli connection up id "$HOME_SSID" >/dev/null 2>&1 \
      || nmcli device wifi connect "$HOME_SSID" >/dev/null 2>&1
    sleep 2
    iw dev wlo1 link | sed -n '2p' ;;
  *) echo "usage: $0 {join PASSWORD|status|restore}" >&2; exit 2 ;;
esac
