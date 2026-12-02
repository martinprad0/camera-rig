#!/usr/bin/env bash
# Join the camera's Wi-Fi Direct AP, run the PS2 controller remote, then put the
# home network back -- including on Ctrl-C, via the trap.
#
#   sony/run.sh PASSWORD      join, run, restore
#   sony/run.sh               already joined; just run
#
# Before running: on the camera, MENU -> Network -> PC Remote Function,
# PC Remote = On, Cnct Method = Wi-Fi Direct, and leave that screen up. The AP
# stops beaconing when the screen times out or the body sleeps.
set -uo pipefail
# The camera project is a sibling folder; this launcher only drives it.
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT="$(cd "$HERE/../../zve10-camera" && pwd)"
JOINED=0
restore() {
  if [[ $JOINED -eq 1 ]]; then
    echo; echo "==> restoring the home network"
    "$PROJECT/tools/wifi_hold.sh" restore
  fi
}
trap restore EXIT

if [[ $# -ge 1 ]]; then
  "$PROJECT/tools/wifi_hold.sh" join "$1" || exit 1
  JOINED=1
fi
cd "$PROJECT"
exec toolbox run -c python python3.11 "$HERE/camera_remote.py"
