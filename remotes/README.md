# Gamepad Remotes

Drive the devices under test from the PS2 DualShock on the `0810:0001` "Dual PSX" USB adapter.
This folder exists so the pad's code lives in **one place, outside the device projects**:

    ../zve10-camera/          the ZV-E10 camera         (knows nothing about the pad)
    ../scorp-gimbal/     the SCORP Mini 3 Pro gimbal (knows nothing about the pad)
    ../remotes/       this folder: pad reading + the remotes that map it onto each device

The dependency points one way only. The remotes here import each device's protocol code from its
own project; neither device project imports anything from here, and the two device projects do not
import from each other. Keep it that way: a new device gets its own folder and a new remote here.

## Layout

    remote.py                **THE FINAL SCRIPT: one pad, gimbal + camera at the same time.** `python3 remote.py --go`
                             (preview without --go). See docs/02-unified-remote.md

    wiimote_remote.py        Wii Remote (+ Motion Plus, + Nunchuk) -> gimbal + camera, with a GTK window showing the liveview and
                             every control. B = gimbal follows the remote, Home = sync, 1/2 = store/go to angles,
                             d-pad = zoom/select, +/- = change setting, A = record/photo. See docs/03-wiimote-remote.md

    common/pad.py            dependency-free reader for the adapter's /dev/input events (host python) + PadState
    common/wiimote.py        dependency-free Wii Remote reader: buttons, Nunchuk stick, rumble, calibration, gyro/accel orientation
    common/camera_wifi.py    rejoins the camera's saved Wi-Fi Direct network (nmcli) when the Wii Remote app loses the camera
    tools/wiimote_check.py   calibrate the Wii Remote (--calibrate) and watch its buttons and angles
    tools/pad_learn.py       print the pad's button and axis events, to learn or check a mapping

    gimbal/gimbal_control.py the gimbal logic as a class (used by remote.py and gimbal_remote.py)
    gimbal/gimbal_remote.py  gimbal only. PS2 pad -> SCORP Mini 3 Pro. Left stick = yaw/pitch, L2/R2 = roll,
                             L2+R2 = recentre roll. Preview by default, --go to drive.
                             Imports ../scorp-gimbal/tools/feiyu/protocol.py

    sony/camera_worker.py    the camera's connection thread (used by remote.py and camera_remote.py)
    sony/camera_remote.py    camera only, over USB or Wi-Fi. PS2 pad -> ZV-E10 (right stick zoom, Circle record, d-pad steps
                             ISO/shutter/aperture). Imports ../zve10-camera/tools/backends.py
    sony/run.sh              joins the camera's Wi-Fi Direct AP, runs the Sony remote, restores the network
    sony/learn.py, rawlog.py Sony-era pad mapping tools (evdev)

    docs/00-pad.md           the adapter, the button/axis codes, the analog-mode trap
    docs/01-gimbal-remote.md the gimbal remote: mapping, what it does to the gimbal, what is verified
    docs/02-unified-remote.md the final script: controls, requirements, what it changes, what is verified
    docs/03-wiimote-remote.md the Wii Remote script: controls, following, calibration, what is verified
    results/                 run logs (gitignored)

## Two environments, on purpose

| Remote | Runs on | Why |
|---|---|---|
| **`remote.py`** (gimbal + camera over Wi-Fi) | **host** `python3` (3.14) | the gimbal needs D-Bus; the camera's Wi-Fi client is pure Python. No USB camera from here (pyusb is toolbox-only). **Started inside the toolbox it relaunches itself on the host** (`common/hostexec.py`, via `flatpak-spawn --host`), so `toolbox run -c python python3.11 remote.py` works too |
| `gimbal/gimbal_remote.py` | **host** `python3` (3.14) | needs D-Bus + PyGObject for BlueZ, which the host has; reads the pad through `common/pad.py`, so it needs no `evdev` |
| `sony/camera_remote.py` | **`python` toolbox**, `python3.11` | needs `gphoto2`/`pyusb`/`evdev` from that toolbox; launched by `sony/run.sh` |

The toolbox has `evdev` but no D-Bus; the host has D-Bus but no `evdev`. Rather than install into either,
`common/pad.py` reads the kernel's `struct input_event` records directly.

## Running

    python3 remote.py                                # PREVIEW of both devices: sends nothing
    python3 remote.py --go                           # THE FINAL SCRIPT: gimbal + camera together
    python3 gimbal/gimbal_remote.py --go             # the gimbal alone
    python3 tools/pad_learn.py 30                    # watch the pad for 30 s
    python3 tools/wiimote_check.py --calibrate       # once per Wii Remote
    python3 wiimote_remote.py [--preview]            # Wii Remote + window (live by default; --preview simulates the gimbal)

    sony/run.sh PASSWORD                             # join the camera's Wi-Fi Direct, run, restore the network
    sony/run.sh                                      # already joined

**The pad must be in analog mode** (its centre button lights up), or the sticks send nothing.

## Status and known quirks

- **Sony remote, after the move: verified 2026-09-21 over Wi-Fi Direct.** `sony/run.sh` (no password: the PC was
  already joined to the camera's `DIRECT-...` network) found the pad on both adapter nodes, saw no camera on USB,
  connected over Wi-Fi PTP/IP at 192.168.122.1 (`SDIOConnect(1..3)` all `0x2001`), and drove it: right-stick zoom
  worked in both directions (22 -> 54 -> 38 -> 0 of 100, aperture following the lens) and ISO steps were
  confirmed by the camera (10000 -> 12800).
- **Stop the Sony remote with Start, or send SIGINT to the *Python* process.** `run.sh` ends in
  `exec toolbox run ...`, so killing the launcher (for example with `timeout`) does not reach the Python child: it
  keeps running, still connected to the camera. Found the hard way; nothing was left running after cleanup.
- `../zve10-camera/tools/restore_golden.py` is USB-only (libgphoto2). Over Wi-Fi it reports every property as
  "child died", which says nothing about the camera. After a Wi-Fi session, restore settings from the pad or over USB.
- The gimbal remote and the Sony remote both read the same pad but have not been run together.
