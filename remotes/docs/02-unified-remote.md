# The unified remote: `remote.py`

One PS2 pad driving the SCORP Mini 3 Pro gimbal (Bluetooth) and the Sony ZV-E10 camera (Wi-Fi Direct) in one process.

    python3 remote.py                 # PREVIEW: reads the pad, shows what it would do, connects to nothing
    python3 remote.py --go            # live

## Controls

| Control | Device | Does |
|---|---|---|
| Left stick X / Y | gimbal | yaw / pitch, proportional |
| L2 / R2 | gimbal | roll left / right, fixed speed while held |
| L2 + R2 together | gimbal | recentre the roll (lands within a few degrees of 0) |
| L1 | gimbal | dead-man, only with `--deadman` |
| Right stick Y | camera | zoom: up = tele, down = wide, centre = stop |
| Circle | camera | start / stop movie recording |
| Cross / Triangle / Square | camera | select ISO / shutter speed / aperture |
| D-pad up / down | camera | step the selected setting |
| Start | both | quit |

No control is shared between the devices, so nothing conflicts.

## Where to run it

On the host: `python3 remote.py`. If you start it the way the Sony remote is started, `toolbox run -c python python3.11 remote.py`, it
notices the toolbox has no D-Bus and **relaunches itself on the host** through `flatpak-spawn --host` (`common/hostexec.py`), printing
`no D-Bus here (toolbox); relaunching on the host python3 ...`. It cannot loop: the relaunched process refuses to relaunch again.
Checked from the toolbox: a preview, and a live 6 s run that connected both devices and restored the gimbal on exit. Not checked:
Ctrl-C from a real terminal through the bridge (flatpak-spawn is documented to forward it, but this was tested without a terminal);
**Start on the pad always quits cleanly**, so prefer that.

## Before you run it

1. Pad in **analog mode** (centre button lit) or the sticks send nothing.
2. Gimbal connected in Bluetooth: `bluetoothctl connect XX:XX:XX:XX:XX:XX`.
3. Camera on, PC Remote = On over **Wi-Fi Direct**, and this PC joined to its `DIRECT-...` network. `sony/run.sh PASSWORD`
   joins it; `../zve10-camera/tools/wifi_hold.sh restore` gets the home network back afterwards. (Bluetooth is unaffected
   by the Wi-Fi switch.)

**USB to the camera is not available from this script.** USB needs `pyusb`, which only the `python` toolbox has, and the
gimbal needs D-Bus, which only the host has. For a USB camera use `sony/run.sh` (camera only).

## What it does to each device

- **Gimbal** (`gimbal/gimbal_control.py`, same as the gimbal-only remote): sets follow mode 4 and the stored yaw/pitch joystick
  speed to 2.5x (18 -> 45). Both are read back to confirm and **restored on exit**, also confirmed.
- **Camera** (`sony/camera_worker.py`, the same worker thread the Sony remote uses): connects and reads state; writes only when you
  press something. Zoom is stopped and the session closed on exit. **ISO / shutter / aperture changes stay on the camera**, and
  Circle writes a clip to the card.

## When a device is missing

Each device starts independently. If one cannot be reached the other still works, and start-up says so loudly
(`*** CAMERA IS OFF: ...`) and the status line shows `camera OFF`. `--strict` refuses to start instead;
`--no-gimbal` / `--no-camera` choose one device on purpose. If neither is reachable it exits.

## Options

    --go                 really drive the devices (default is a preview)
    --no-gimbal / --no-camera   only one device
    --strict             refuse to start unless every wanted device is reachable
    --delay N            wait N seconds before reading the pad (time to get ready)
    --seconds N          auto-quit after N seconds
    gimbal:  --addr --max --roll-speed --speed-boost --keep-speed --deadzone --invert-pitch --deadman --keep-mode

## Verified (2026-09-21, `results/remote-all-20260921-123536.jsonl`, 70 s live, both devices)

| Device | Evidence |
|---|---|
| Gimbal | 222 move + 239 roll + 15 recentre frames sent; yaw -47..+38, pitch -40..+10, roll to both +-25 limits; full-stick yaw 11.6 deg/s mean (7.6 before the boost); mode and speeds set and restored, confirmed by read-back |
| Camera | zoom moved both ways; ISO stepped 12800 -> 16000 -> 20000 -> 25600, every write acknowledged (`rc 0x2001`); no recording |

Also checked: a preview run (connects to nothing), and a short live run with no pad input that connected both devices and shut
both down cleanly (`results/remote-all-20260921-123502.jsonl`).

## Not verified

- **Circle (record) through the unified script.** The Sony remote's record path is unchanged and was not pressed.
- The shutter and aperture keys (Triangle / Square) through this script; only ISO was used.
- Pitch speed under the boost: 9 full-stick samples, 10.2 deg/s, too few to call.
- Long runs: everything above is a 70 s session.

## How it is put together

    remote.py                 the script: pad loop + status display; imports the four pieces below
    common/pad.py             pad reader + PadState (sticks, held buttons, d-pad presses)
    gimbal/gimbal_control.py  GimbalController: link, settings, one control tick, recentre, shutdown
    sony/camera_worker.py     CameraWorker: the camera's connection thread, status line
    ../scorp-gimbal/tools/feiyu/protocol.py    gimbal frame codec (imported, not copied)
    ../zve10-camera/tools/backends.py               camera backend (imported, not copied)

`gimbal/gimbal_remote.py` and `sony/camera_remote.py` are the single-device remotes; they share the same modules.
