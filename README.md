# camera-rig

**One gamepad drives a FeiyuTech SCORP Mini 3 Pro gimbal and a Sony ZV-E10 camera from Linux, with no vendor SDK.** Pan, tilt and roll the gimbal with the left stick; zoom, record and change ISO, shutter and aperture with the right side of the pad. Or point a Wii Remote and the gimbal follows it, with the camera's live view in a GTK window.

Neither company supports this. FeiyuTech publishes no SDK, and Sony's Camera Remote SDK leaves out the original ZV-E10. Both protocols were worked out here, documented, and checked against real hardware.

![Architecture, the gimbal's frame format, real decoder output and the measured camera transports](docs/overview.png)

## What's in the repo

| Folder | What | Highlights |
|---|---|---|
| [`scorp-gimbal/`](scorp-gimbal/) | The gimbal's Bluetooth LE protocol | Frame codec (`tools/feiyu/protocol.py`, pure Python, no dependencies), GATT probing, decoders, rotate / mode / joystick tools. The codec parses all 228 captured frames with 0 CRC errors and re-encodes each byte-for-byte. |
| [`zve10-camera/`](zve10-camera/) | The camera over PTP (USB) and PTP/IP (Wi-Fi) | Four transports measured: USB PTP liveview at 9.24 Mbit/s and ~2 ms per command; Wi-Fi PTP/IP with optical zoom and 5.75 fps liveview. A 141-property map of what each setting really does on this body. |
| [`remotes/`](remotes/) | The controllers | `remote.py`: one PS2 pad, gimbal + camera at once. `wiimote_remote.py`: Wii Remote + MotionPlus + Nunchuk, GTK window with liveview, stored angles, follow mode. |
| [`tests/`](tests/) | Offline tests | Codec against a real capture, any chunking of the BLE stream, corruption handling, documented byte examples. |

Dependencies point one way: the device folders know nothing about pads, and the remotes import the device code. Adding a device means a new folder and a new remote.

## Highlights from the write-ups

- **Gimbal** ([`scorp-gimbal/docs/`](scorp-gimbal/docs/)): the unit speaks FeiyuTech's "AK" protocol on BLE service `0xFFFF` (write `ff01`, notify `ff02`). Frame: `a5 5a | src | dest | cmd:u16 | msg | len:u16 | data | CRC-16/XMODEM`, command type in the top 3 bits. The first command sent, `rotate.py --deg -90 --go`, turned the yaw to exactly −90.00° in about 3 seconds with no pairing handshake.
- **Camera** ([`zve10-camera/docs/`](zve10-camera/docs/)): USB streaming (UVC) and USB control (PTP) are mutually exclusive on this body, so the useful split is video over the cable and control over Wi-Fi. The PTP surface is wider than Sony documents: movie recording, focus stepping and optical zoom all work.
- **Remotes** ([`remotes/docs/`](remotes/docs/)): pad mapping, the analog-mode trap of cheap PS2 adapters, Wii Remote orientation from gyro + accelerometer, and what each remote changes on the devices (and restores on exit).

## Try it

Offline, no hardware needed:

```sh
python3 -m unittest discover -s tests -v
python3 scorp-gimbal/tools/decode_capture.py tests/fixtures/scorp-notify.jsonl
```

With the hardware (Linux, BlueZ, Python 3.11+, `dbus-python`, PyGObject; `pyusb` for the camera over USB):

```sh
bluetoothctl connect <gimbal address>          # once; it shows up as FY_SCORP_M3P_xx
export SCORP_ADDR=<gimbal address>
python3 remotes/remote.py                      # preview: reads the pad, prints what it would do
python3 remotes/remote.py --go                 # live: gimbal over BLE, camera over Wi-Fi Direct
```

Every tool that moves hardware previews by default and needs `--go`. Settings changed on the camera are logged so they can be restored (`zve10-camera/tools/restore_golden.py`).

## Status

Working and used: gimbal control (yaw, pitch, roll, recentre), camera zoom, record and exposure stepping, both remotes. Open questions (UVC video + Wi-Fi control at the same time, joystick values above ±255) are tracked in the findings docs, each tagged *measured*, *from the app* or *open*.

## Legal

This is independent interoperability work, not affiliated with or endorsed by FeiyuTech or Sony. The gimbal protocol was learned from captured Bluetooth traffic and by reading the vendor's Android app to make this hardware work with Linux. The repository contains only original code and protocol documentation (frame layouts and numeric command IDs). No vendor code, APK or decompiled source is included; `scorp-gimbal/tools/extract_ids.py` shows how the ID table can be regenerated from your own copy of the app.

## License

MIT
