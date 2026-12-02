# The device: FeiyuTech SCORP Mini 3 Pro

Everything here is tagged with where it came from:

- **[measured]** — observed from this unit on this PC, reproducible with a tool in `tools/`
- **[vendor]** — FeiyuTech's own product page
- **[third-party]** — someone else's repo or write-up; not verified on this unit

## Identity

| | |
|---|---|
| Model | Feiyu SCORP Mini 3 Pro |
| BLE name | `FY_SCORP_M3P_9D` — the app matches it with `FY_SCORP_M3P_[A-F0-9]{1,2}`, so `9D` is a 1–2 hex-digit unit id (it is not the address's last byte, `9E`) [app] |
| Address | `XX:XX:XX:XX:XX:XX`, public [measured] |
| Host adapter | Intel AX-series, hci0, BlueZ 5.87 |
| Pairing state | paired, bonded, trusted, connected [measured] |
| Advertised appearance | `0x03C0` — HID Generic [measured] |
| Advertised UUIDs | GAP, GATT, HID (`1812`), vendor `ffff` [measured] |

## Vendor specification [vendor]

Payload about 2 kg, body about 1 kg. Tilt +163° to −145°, roll +70° to −245°, pan
360° continuous. 4500 mAh, up to 14 h, 6.8–8.4 V. 1.3" touchscreen. AI Tracking 4.0
(18 m). Type-C-to-Type-C camera control cable in the box, and "easy control for both
wired and Bluetooth connections". Apps: **Feiyu ON** (phone mounted) and **Feiyu SCORP**
(camera mounted, controls the gimbal over Bluetooth). Modes listed: panorama, motion
timelapse, trajectory timelapse, auto rotation.

FeiyuTech publishes **no SDK, API or protocol document** for this product. Neither
the product page nor the Smart Remote page mentions one.

## GATT table [measured, `tools/gatt_dump.py`]

Four services; no Device Information (`180A`), no Battery (`180F`), no DFU/OTA service
visible.

| Service | Characteristic | Flags | Notes |
|---|---|---|---|
| `1801` GATT | `2a05` Service Changed | indicate | |
| `1800` GAP | `2a00` Device Name | read | `FY_SCORP_M3P_9D` |
| | `2a01` Appearance | read | `00 00` (advert says `0x03C0`; they disagree) |
| | `2aa6` Central Address Resolution | read | `00` — not supported |
| **`ffff` vendor** | **`ff01`** | **write-without-response** | command channel (confirmed by the app; never written by us yet) |
| | **`ff02`** | **notify** (+CCCD) | telemetry stream, see `03-decompiled-protocol.md` |
| `1812` HID | `2a4a` HID Information | read | `11 01 00 01`: HID 1.11, no country, remote-wake |
| | `2a4b` Report Map | read | 176 bytes, decoded below |
| | `2a4c` Control Point | write-no-resp | |
| | `2a4e` Protocol Mode | read/write | `01` = Report Protocol |
| | `2a4d` Report ×6 | mixed | `0039` `003d` `0047` (notify) `0041` `0053` (write) `0044` (read/write/notify) |
| | `2a22` `2a32` `2a33` | | boot keyboard input / output, boot mouse input |

`ff01`/`ff02` is the whole custom interface: one pipe in, one pipe out. It is not the
Nordic UART service the Feiyu G5 uses (see `01-protocol-notes.md`).

## The HID side [measured]

The 176-byte report map declares four top-level collections:

| Report ID | Collection | Content |
|---|---|---|
| 1 | Mouse | 3 buttons; relative X, Y and wheel (Usage 0x38), 8-bit signed |
| 2 | Keyboard | modifiers + 6 keys; 5 LEDs as output |
| 3 | Consumer control | 8 one-bit usages: `0xCD` play/pause, `0xA0`, `0x82`, `0xB6` prev, `0xEA` vol-, `0xE9` vol+, `0x22D`, `0x22E` |
| 4 | **Vendor, page `0xFFFF`, usage `0xA5`** | **127-byte output report** (usages `0xA6`, `0xA9`) |

Report 4 is a second, HID-carried command channel with a 127-byte payload. Its purpose
is unknown.

**Side effect to know about:** BlueZ's `uhid` bridge has already registered this gimbal
with the OS as `FY_SCORP_M3P_9D Mouse` and `... Keyboard` (`/proc/bus/input/devices`).
While connected, the gimbal's own controls can move the pointer or type on this PC. This is
almost certainly the camera-shutter / remote-trigger path (phone-style volume-key
shutter), not gimbal motion. Worth remembering when testing with the buttons.

## Not yet established

Answered by the decompiled app (`03-decompiled-protocol.md`): `ff01` takes the same `a5 5a` AK
frames `ff02` emits; the protocol is `protocolType 2`; no keep-alive was found. Still open:

- Whether the vendor "activation" state gates control (read `ACTIVE_STATUS` to see).
- What the mouse/keyboard/consumer reports carry for each physical control; likely the same
  key events the app sees as `KEY_FUNCTION_EVENT`.
- What HID report 4 (vendor, 127-byte output) is for.
- Firmware version: no readable characteristic; the `FIRMWARE_VERSION` GET should give it.
- Whether the gimbal permits more than one BLE central at once (PC and phone). It was already
  connected to this PC when we started, so the phone app may need it disconnected first.
