# FeiyuTech Testing

Controlling a **FeiyuTech SCORP Mini 3 Pro** gimbal from this PC (Fedora Silverblue 44)
over Bluetooth Low Energy. Sister project to `../zve10-camera`, which does the same job
for the ZV-E10 camera.

## Where things stand

The protocol is decoded. Decompiling the vendor's Android app (Feiyu SCORP 1.5.12)
revealed the whole command format, and it matches everything the gimbal has streamed to us.
A working codec exists and parses all 228 captured frames with no errors. **The first command has been
sent and worked**: `tools/rotate.py --deg -90 --go` turned the yaw to exactly −90.00° in about
3 seconds, with no handshake. The gimbal can be driven from a PS2 pad; that remote lives in `../remotes/`.

## The headline findings

- FeiyuTech publishes no SDK, but **its Android app decompiles cleanly** and contains the
  entire protocol. No phone capture was needed.
- This unit is model `SCORP_M3P` on the **"AK" protocol**: BLE service `0xFFFF`, write `ff01`,
  notify `ff02`.
- Frame: `a5 5a | src | dest | cmd:u16 | msg | len:u16 | data | CRC-16/XMODEM`, little-endian.
- Telemetry decodes: pitch, roll, yaw, battery grid, follow mode, attached peripherals.
- **Joystick control** is one 5-byte command, ±255, resent every 30 ms and ended with zeros.
- The only public reverse-engineering project (Feiyu G5) uses the *legacy* protocol and does
  not apply, except for the shared framing and CRC.
- The gimbal also enumerates as a HID mouse + keyboard + consumer control on this PC.

## Layout

    docs/00-device.md            identity, vendor spec, full GATT table, HID report map
    docs/01-protocol-notes.md    what the wire showed, the G5 material, and what I got wrong
    docs/03-decompiled-protocol.md  **the protocol**: frame format, telemetry fields,
                                 joystick command, command ids, provenance and caveats
    docs/02-findings.md          dated results log and open questions
    tools/gatt_dump.py           print the GATT table BlueZ has cached. Passive
    tools/gatt_probe.py          read the readable, listen to the notifiable. Never writes
    tools/feiyu/protocol.py      frame codec, stream parser, telemetry decoder. Pure Python
    tools/feiyu/ids.json         the app's 90 command ids, 14 targets, 30 user params
    tools/rotate.py              send one rotate-to-angle command and watch it arrive
                                 (dry run unless --go)
    (the PS2 pad remote is NOT here: it moved to ../remotes/gimbal/. That folder imports
     tools/feiyu/protocol.py from this project; nothing here knows about the pad)
    tools/set_mode.py            set the follow mode (0-4) and confirm from telemetry; dry run unless --go
    tools/joystick.py            joystick burst or closed-loop --roll-to; this is how ROLL is driven
    tools/gyro_offset.py         EXPERIMENTAL cmd-115 phone-gyro stream (the only roll path in the
                                 app); dry run unless --go
    tools/decode_capture.py      decode a captured .jsonl into named frames. Offline
    tools/extract_ids.py         regenerate ids.json from a fresh decompile
    env/setup.sh                 JDK in the `dev` toolbox + jadx under env/jadx
    apk/, decompiled/            the vendor app and its decompilation (gitignored)
    results/                     raw JSON-lines from each run (gitignored)

## Running

Both tools use the host `python3` (3.14) with `dbus-python` and PyGObject, which are
already installed, so there is **nothing to install yet**. This differs from
`zve10-camera`, which lives in the `python` toolbox on 3.11. When we need `bleak` or
similar for the control app, follow the same rules as `zve10-camera/env/setup.sh`: the
3.11 site-packages are shared with the audio/ML projects, so install only what is missing
and never `--upgrade`.

    bluetoothctl connect XX:XX:XX:XX:XX:XX     # if not already connected
    python3 tools/gatt_dump.py
    python3 tools/gatt_probe.py --listen 15    # move/press the gimbal meanwhile
    python3 tools/decode_capture.py            # decode the newest capture into named frames

## Safety rules for this project

- Commands are sent one at a time by tools that default to a dry run and need `--go`. Send
  motion with the gimbal clear of people and obstacles, and prefer the camera removed until the
  axis directions are confirmed. Ctrl-C in `rotate.py` sends a joystick-zero stop.
- Never send firmware-update, restart, reset-to-defaults, gyro-calibration or `ACTIVE_DEVICE`
  commands (see `03-decompiled-protocol.md`).
- HID report 4 stays untouched; its purpose is still unknown.
