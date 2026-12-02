#!/usr/bin/env bash
# Install the ZV-E10 test toolchain into the existing `python` toolbox,
# targeting python3.11. No new toolbox, no venv.
# Idempotent — rerun after editing the lists below.
set -euo pipefail

TB=python
PY=python3.11

command -v toolbox >/dev/null || { echo "toolbox not found"; exit 1; }
toolbox list -c 2>/dev/null | grep -qw "$TB" || { echo "no '$TB' container; see 'toolbox list'"; exit 1; }

# System tools. These land in the container's own /usr, so they touch neither
# the host ostree image nor $HOME. Deliberately no python3-* packages here:
# Fedora builds those against the image's default 3.14, not 3.11.
DNF_PKGS=(
  gphoto2 libgphoto2-devel       # transport A: generic PTP client + headers
  python3.11-devel               # to build python-gphoto2 for 3.11
  gcc pkgconf-pkg-config
  v4l-utils                      # transport B: what the body offers as UVC
  usbutils libusb1-devel         # raw USB when gphoto2 will not reach
  wireshark-cli tcpdump          # transport C: watch a client that speaks Sony's dialect
  nmap iproute iw                # find the camera on the air; what it listens on
  jq git
)

# Python 3.11 packages.
#
# ~/.local/lib/python3.11/site-packages is SHARED by every project on this
# interpreter and already holds ~330 packages, including an audio/ML stack
# (torch, librosa, numba, demucs, spotdl) and opencv-python. So:
#
#   - install ONLY what is genuinely missing, never a convenience list;
#   - never pass --upgrade, which silently bumps shared transitive deps;
#   - never install a second distribution of a module that already exists.
#
# Both mistakes were made once and had to be undone: --upgrade took numpy to
# 2.4.6, breaking numba (needs <2.4) and opencv-python (needs <2.3), and
# adding opencv-python-headless alongside opencv-python left a broken `cv2`
# when the duplicate was removed, since they share the same package directory.
# "<pip name>:<import name>" — they differ for pyusb, and guessing wrong makes
# the skip check useless and reinstalls on every run.
PIP_PKGS=(
  "gphoto2:gphoto2"              # python-gphoto2; not packaged by Fedora
  "pyusb:usb"                    # hand-rolled PTP over bulk endpoints
)
# Deliberately absent: opencv (opencv-python 4.12 is already installed and
# provides cv2), numpy and pillow (already present). Check before adding.

echo "==> dnf install in '$TB'"
toolbox run -c "$TB" sudo dnf install -y "${DNF_PKGS[@]}"

echo "==> pip ($PY --user) — shared site-packages, so no --upgrade"
# Record the health of the shared environment first, so any damage is
# attributable rather than discovered weeks later.
echo "--- pip check before ---"
toolbox run -c "$TB" "$PY" -m pip check || true
for entry in "${PIP_PKGS[@]}"; do
  pkg="${entry%%:*}"; mod="${entry##*:}"
  if toolbox run -c "$TB" "$PY" -c "import $mod" 2>/dev/null; then
    echo "  $pkg already importable as '$mod', skipping"
  else
    toolbox run -c "$TB" "$PY" -m pip install --user "$pkg"
  fi
done
echo "--- pip check after (must match 'before') ---"
toolbox run -c "$TB" "$PY" -m pip check || true

echo "==> versions"
toolbox run -c "$TB" bash -lc "
  gphoto2 --version | head -2
  v4l2-ctl --version
  $PY -c 'import sys, gphoto2, cv2, usb.core, numpy; print(\"py\", sys.version.split()[0], \"| python-gphoto2\", gphoto2.__version__, \"| cv2\", cv2.__version__, \"| numpy\", numpy.__version__)'
"
echo "==> done.  toolbox enter $TB   then use $PY"
