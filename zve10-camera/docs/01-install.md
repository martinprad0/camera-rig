# What to install, and where

## Where: the existing `python` toolbox, on python3.11

No new container and no virtualenv. The Sony toolchain goes into the
**`python` toolbox** that already exists on this machine. It was checked for
fitness first, and it has everything the job needs:

- `fedora-toolbox:43`, carrying Python **3.11**, 3.12 and 3.14.6 — we target
  **3.11**, the interpreter this container exists for and the one the
  `~/bin/python/python3.11` and `pip3.11` wrappers already point at
- `/dev/bus/usb` is visible → USB PTP reaches the camera (transport A)
- `/dev/video*` is visible → the UVC path works (transport B)
- host network namespace, `wlo1` at 192.168.2.16 → PTP/IP over Wi-Fi is
  reachable (transport C)

Installing with `dnf` inside that container is genuinely isolated: those
packages land in the container's own `/usr`, not in the host ostree image and
not in `$HOME`. That is why this needs no separate environment to stay tidy.

Targeting 3.11 also resolves the `$HOME`-sharing problem cleanly. Toolbox
shares `$HOME`, and the host runs Python 3.14 — so `pip install --user` against
3.14 would write to `~/.local/lib/python3.14/site-packages`, which the *host*
interpreter reads, leaking container-built C extensions into host scripts.
Against 3.11 there is no such hazard: the host has no 3.11 at all, so
`~/.local/lib/python3.11/site-packages` is the container's alone. `pip3.11
--user` is therefore both the house convention and the safe choice.

The project itself lives at `~/opt/python3.11/hardware/zve10-camera`, next to
`spotdl_gui` and `stemgen_gui` — flat directories of `.py` files, no
per-project venv.

### How this sits next to the xwiimote tooling

Measured rather than assumed, because it decides where our packages go.

The xwiimote Python binding is installed as an egg at
`~/.local/lib64/python3.14/site-packages/xwiimote-1-py3.14-linux-x86_64.egg`,
with `libxwiimote.so.2` in `~/.local/lib`. Toolbox shares `$HOME`, so that
location is visible from **both** the host and the `python` container, and it
imports cleanly from either:

| Interpreter | Result |
|---|---|
| host `/usr/bin/python3` — 3.14.7 | imports OK |
| `python` toolbox `python3.14` — 3.14.6 | imports OK |
| `python` toolbox `python3.11` | imports OK (with a `pkg_resources` deprecation warning) |

So it is fair to call xwiimote part of the shared Python setup — it is not
walled off from the toolbox, and putting the Sony work in that same toolbox is
consistent with it.

Two details are worth stating precisely, because they change what commands
work. `~/bin/scripts/wiimote_mouse` execs
`sudo -E env PYTHONPATH=... LD_LIBRARY_PATH=... python3 ...uinput_mouse.py`
— plain `python3`, which resolves to the **host** 3.14.7, not to the
`~/bin/python/python3.11` wrapper. It runs on the host under `sudo` because it
needs `uinput`, and the host has `python3-uinput` layered for that. And the
egg is built only for 3.14; there is no 3.11 build of it.

That leaves one genuine choice for our own packages. xwiimote's house style is
`~/.local` — shared, so a single install serves host and container. The setup
script instead puts `python-gphoto2` in the container's own site-packages,
because it is a compiled extension built on Fedora 43 and `~/.local/lib/python3.14`
is read by the host's 3.14 too; keeping it container-side avoids surprising a
host script. Say the word and it can follow the `~/.local` convention instead.

## What gets installed

### Already present, nothing to do

| Piece | Where | Note |
|---|---|---|
| `libgphoto2 2.5.33` | host | pulled in by GNOME. Much newer than the 2.5.28 in the widely-cited "ZV-E10 does not support generic capture" report, so that report is not evidence about this setup. |
| libgphoto2 udev rules | host | `40-libgphoto2.rules`, `70-camera.rules`. These are what give your login session an ACL on the camera's USB node; without them every call needs root. |
| `uvcvideo`, `v4l2loopback` | host, both loaded | transport B, and re-routing it into other apps |
| `ffmpeg 8.1.2` | host wrapper + `ffmpeg` toolbox | capture and eyeball transport B |

### Into the toolbox, via dnf

System-level tools only. These land in the container's own `/usr`, so they stay
out of the host image and out of `$HOME`. Deliberately **no `python3-*`
packages**: Fedora builds those against the image's default 3.14, not 3.11, so
they would be installed for the wrong interpreter. That is not academic — the
first attempt at this pulled `python3-opencv`, which dragged in GDAL and over a
gigabyte of `proj-data-*` cartographic tables for a Python we are not using.
The pip wheel below has none of that.

| Package | Why |
|---|---|
| `gphoto2` | the CLI — our generic-PTP client for transport A. Fedora 43 ships **2.5.28**, older than the host library; camera support lives in the library, not the CLI, so this is fine, but record it with any result. |
| `libgphoto2-devel` | 2.5.33 headers, to build the Python bindings |
| `python3.11-devel` | 3.11 headers, same reason |
| `gcc`, `pkgconf-pkg-config` | same |
| `v4l-utils` | `v4l2-ctl`, to enumerate what the camera actually offers as a UVC device — the honest way to confirm the 720p ceiling instead of trusting the manual |
| `usbutils`, `libusb1-devel` | `lsusb`, and building against libusb |
| `wireshark-cli`, `tcpdump` | transport C. There is no Linux client for Sony's Wi-Fi remote protocol, so to learn it we watch something that has one. |
| `nmap`, `iproute`, `iw` | find the camera on the air, see which ports it opens |
| `jq`, `git` | housekeeping |

### Into python3.11, via `pip --user`

Lands in `~/.local/lib/python3.11/site-packages` — which only this container
reads, but which **every project on this interpreter shares**. It already holds
around 330 packages, including an audio/ML stack (torch, torchaudio, librosa,
numba, demucs, spotdl, soundfile) and `opencv-python 4.12`. Treat it as a
populated shared environment, not a blank one:

- install only what is genuinely missing;
- never pass `--upgrade`, which silently bumps shared transitive dependencies;
- never add a second distribution of a module that already exists.

Both of the last two were violated on the first attempt and had to be undone.
`--upgrade` took `numpy` to 2.4.6, which broke `numba` (requires `<2.4`, and it
is a `librosa` dependency, so the `demucs`/stemgen path went with it) and
`opencv-python` (requires `<2.3`). Separately, installing
`opencv-python-headless` next to the existing `opencv-python` left a **broken
`cv2`** when the duplicate was removed, because the two distributions share one
package directory and the uninstall took shared files with it; `opencv-python`
had to be force-reinstalled. `numpy` and `pillow` are now back at 2.2.6 and
12.0.0, and `pip check` reports only the two conflicts that predate this
project (`pipreqs`/`ipython`, `shazamio`/`anyio`).

`env/setup.sh` now guards against a repeat: it prints `pip check` before and
after, and skips anything already importable. **The two lines must match.** If
`after` has gained an entry, this project broke something and it needs undoing
before going further.

| Package | Why |
|---|---|
| `gphoto2` (python-gphoto2) | bindings over libgphoto2 — the real work happens here, not in the CLI. Not packaged by Fedora, so it compiles against `libgphoto2-devel` + `python3.11-devel`. |
| `pyusb` | raw PTP containers over bulk endpoints, for commands gphoto2 does not expose |

That is the whole list. `cv2` for decoding and timing the liveview stream comes
from the `opencv-python` already installed, and `numpy` and `pillow` are already
there too. `fastapi` is left out until there is something to serve.

## Verified working

    py 3.11.15 | python-gphoto2 2.6.4 | cv2 4.12.0 | numpy 2.2.6 | pillow 12.0.0
    gphoto2 CLI 2.5.28 | v4l2-ctl 1.32.0 | host libgphoto2 2.5.33

`setup.sh` is idempotent — a second run installs nothing and reports both
packages already importable.

## Run it

    cd ~/Videos/zve10-camera
    ./env/setup.sh
    toolbox enter python

## The gotcha that will waste your afternoon

When the camera is plugged in, GNOME's GVFS volume monitors grab it.
`gvfsd-gphoto2` claims the USB interface and gphoto2 then fails with *"Could
not claim the USB device"*, or reports no camera at all. This happens on the
**host**, so no container setting prevents it.

Release it before probing:

    gio mount -s gphoto2        # unmount any camera GVFS has taken
    pkill -f gvfsd-gphoto2

`tools/probe-usb.sh` does this for you. In Mass Storage or MTP mode the same
thing happens via `gvfsd-mtp`; the fix is PC Remote mode, which is where the
camera needs to be anyway.

## On the camera

Two menu paths matter, and they fight each other:

- **MENU → Setup → USB Connection → PC Remote** — transport A. Also set
  **MENU → Network → PC Remote Function → PC Remote Cnct Method** to USB, or
  to Wi-Fi Direct / Wi-Fi Access Point for transport C.
- **MENU → Camera Settings2 → USB Streaming** — transport B. Turning this on
  takes the camera out of PC Remote entirely and locks the menus.

Before recording any result, put the body on firmware **2.03** (July 2026,
latest). Sony ships remote-control fixes in these, and numbers taken against
older firmware are not reproducible.

## Deliberately not installing

- **Sony's Camera Remote SDK** — it does not list the original ZV-E10, only
  `ZV-E10M2`. Downloading it to confirm is a fair ten-minute experiment, not a
  dependency.
- **Imaging Edge Desktop under Wine** — Sony's own remote client is
  Windows/macOS only. Running it under Wine to sniff its USB traffic is a
  plausible way to learn the vendor extension, but that is research, not setup.
