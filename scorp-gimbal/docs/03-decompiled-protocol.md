# The protocol, from the decompiled app

Source: **Feiyu SCORP 1.5.12** (`com.feiyutech.feiyuscorp`, 31.5 MB), decompiled with jadx
1.5.6. The gimbal library is intact and readable under `com/feiyutech/lib/gimbal/`
(`protocol/`, `request/`, `parse/`, `ble/`, `data/`). The obfuscation is light: names,
constants and structure survive.

Tags: **[app]** read from the decompiled code, **[wire]** confirmed on this unit's
captured traffic, **[open]** not established.

## Which protocol this gimbal speaks [app] [wire]

`assets/config/devices/scorp_m3p.json`:

```
model SCORP_M3P   officialModel SCORP_Mini3_Pro   productCode DC05
protocolType 2 (= "AK")   series 10
```

`assets/gimbal-ble-properties.json` maps the BLE name regex `FY_SCORP_M3P_[A-F0-9]{1,2}`
to `uuidType 1`, which is service `ffff`, write `ff01`, notify `ff02`. That is exactly this
unit's GATT table, and its name `FY_SCORP_M3P_9D` matches the regex (the suffix is a 1–2
hex-digit unit id).

The app carries three families. This is why the G5 repo's packets did not apply:

| protocolType | Name | Used by | Envelope |
|---|---|---|---|
| 0, 1 | "BeforeAk" (SPG, G6) | Feiyu G5 and older | `a5 5a` + 12-byte joystick, Nordic UART |
| **2** | **"AK"** | **SCORP Mini 3 Pro** | **the envelope below** |

## The AK frame [app] [wire]

All multi-byte fields little-endian. From `AkCmdWriter.generateWholeCmd` (send) and
`AkSplitter` (receive); the two agree byte for byte.

```
offset  size  field
0       2     magic        a5 5a
2       1     src          who sent it (host = 0x03)
3       1     dest         who it is for (0xFF = broadcast)
4       2     cmd          (type << 13) | cmd_id
6       1     msg_id       0 in everything the app sends
7       2     len          length of data
9       len   data
9+len   2     crc          CRC-16/XMODEM over bytes [2, 9+len)
```

Total = `len + 11`. `type`: `0 PUSH, 1 SET, 2 GET, 3 RESPONSE_SET, 4 RESPONSE_GET`.
`src`/`dest` are addresses on the gimbal's internal bus: `0 gimbal A/B/C` (`0,1,2`),
`4 keyboard`, `6 bluetooth`, `7 focus follower`, `8 remote`, `9 USB hub`, `10 AI module`,
`12 vcam`, `13 knob`, `15 image transmission`, `17 BLE remote`, `18 handle BLE`.

**This resolves the two open points from the first session.** The "length byte" I could
not place is the *cmd id*, and the real length is the u16 at offset 7. The `a5 5a 09`
vs `00` difference is `src`.

### Verified against the real capture [wire]

`tools/decode_capture.py` on `results/gatt-probe-20260921-105159.jsonl`:
228 frames, 7 distinct, **0 bad CRC, 0 bytes left over**, and every frame re-encodes to
identical bytes. The frames are:

| Frame | src → dest | Type | Command | Data |
|---|---|---|---|---|
| 76× | USB_HUB → 0x03 | PUSH | `USB_CAMERA_CONNECTION_STATE` (73) | `00 00 00` |
| 152× (6 variants) | GIMBAL_A → broadcast | PUSH | `GIMBAL_STATE` (30) | 17 bytes, below |

### GIMBAL_STATE, 17 bytes (`GimbalStateParser`) [app], values [wire]

| Byte | Field | Seen |
|---|---|---|
| 0 | flags (timelapse bit 7, install orientation bit 6, follow-mode fallback bits 0–2) | `00` |
| 1–2 | pitch, s16, ÷100 → degrees | `0x0190` = **4.00°** |
| 3–4 | roll | `0` = **0.00°** |
| 5–6 | course/yaw | `0xFDB4` = **−5.88°** |
| 7 | battery grid, 0–4 for this model (`electricity.maxGrid=4`) | `04` = full |
| 8 | bit 3 selfie, bit 2 standby | `02` |
| 9 | task type (`6` = tracking module) | `06` |
| 10, 11, 12 | pitch / roll / yaw "strength" | `03–04`, `04–05`, `6f` |
| 13 | handle level | `04` |
| 14–15 | peripherals bitmask, u16 | `0x2024` normally; two one-off frames read `0x0004` and `0xBB8C` |
| 16 | follow mode (`0xFF` = fall back to byte 0 bits 0–2) | `00` |

Angles are signed 16-bit (`MathUtils.bytesToNumber` sign-extends 2-byte values), which is
why yaw `0xFDB4` is −5.88°, not 649°. The angle fields **do track motion**: they moved from 4.0°/−5.88° to 0°/−0.26° when the gimbal was
repositioned by hand, and yaw read −90.00° after a commanded rotate to −90°. **[open]** Which
physical direction is positive is not yet recorded. Bytes 10–12 flicker between adjacent values at rest and I do not
know what physical quantity they are. The two odd bytes 14–15 frames may be real events
or noise; the app treats them as a peripherals bitmask.

## Commands the app sends [app]

### Joystick — the core of "control it remotely"

`AkCmdWriter.controlJoystick`: **PUSH**, dest `0` (gimbal A), cmd `14`, msg 0, data 5 bytes:

```
[ roll_enable:u8 ][ course:s16 ][ pitch:s16 ]
```

Built by `tools/feiyu/protocol.py::joystick()`:

```
stop            a5 5a 03 00 0e 00 00 05 00 00 00 00 00 00 cc 45
course=100 pitch=-50
                a5 5a 03 00 0e 00 00 05 00 00 64 00 ce ff 44 fd
```

This matches the "newer" packet shape the G5 repo quoted second-hand
(`a5 5a 03 00 0e 00 00 05 00 <roll> x y crc`), which is independent corroboration.

Behaviour, from `JoystickController` and the M3P config:

- Values are **clamped to ±255** for AK gimbals (the ±450/±2000 figures in the G5 repo are
  for the legacy protocol).
- It is a **velocity** command, not an angle: you must keep sending. The app repeats every
  **30 ms** (`transmitFrequency`) and, after the last input, **keeps sending zero for 1000 ms**
  (`keepZeroSendingDuration`) so the gimbal always ends on an explicit stop.
- `roll_enable` is held for 14 packets (`keepSendingTimes`) then dropped.
- Sign convention: the app flips pitch for some models (`isPitchSameAsVb2`) and applies
  per-user "reverse" flags read from the gimbal. **[open]** Which way is positive on this
  unit is unknown until we move it.

### Rotate to an absolute angle — sent and verified [wire]

`ROTATE_SPECIFIED_ANGLE` (cmd 93): **SET**, dest **2**, data `[axis:u8][angle:s16, tenths of a degree]`.
Axis `0` yaw ("course"), `1` roll, `2` pitch. Yaw −0.26° → −90.00° in 3.3 s. The gimbal answers
with a PUSH of cmd 93 from src 2, data `[axis][status]` (status 0 = OK); its timing varies (0.1 s
to ~2.6 s after sending), so judge completion from telemetry. It then reports `follow_mode` 3.
**Pitch is clamped at +88.00°** (a request for +90° stops there, still with status 0). Yaw −90° is
left as seen by the operator. Cmd 93 on the roll axis (1) is ignored: no motion and no reply (roll is driven by the joystick, below). `tools/rotate.py` sends it (dry run by default).

    yaw -> -90.0    a5 5a 03 02 5d 20 00 03 00 00 7c fc 2b 09

### Roll is driven by the joystick with `roll_enable = 1` [wire]

`CONTROL_JOYSTICK` (cmd 14) `[roll_enable=1][course s16][pitch s16]`: the `course` value drives **roll**
instead of yaw. Works in follow mode 4 (LOCK_PLUS_R); not tried in other modes. **Positive `course` rolls
left (roll angle decreases); positive roll angle is right.** About 25°/s at 60; a dead band between 40 and
60 ignores small values; overshoot after stopping is 3-8°. Send the app's stop sequence afterwards
(zeros every 30 ms for 1 s, `roll_enable` kept for the first 14). `tools/joystick.py`, dry run by default,
has an open-loop burst and a closed-loop `--roll-to`. Cmd 93 axis 1 and the cmd-115 gyro stream do not
roll it, in mode 3 or 4.

Roll-flag-off joystick, measured: `+course` = yaw right, `+pitch` = pitch angle up (angle +). Roll and pitch
both stop at firmware limits (roll about ±25°, pitch +88° seen); the earlier "3-8° overshoot" for roll was
probably the ±25° limit, not overshoot (see 02-findings, session 5).

### Stored settings: user params, cmd 32 [wire]

`USER_PARAMS` (cmd 32), addressed to dest 2. **GET**: data `[param id]`; the reply is `RESPONSE_GET`, src 2,
data `[param id][value:u16 little-endian]`. **SET**: data `[param id][value:u16 little-endian]`; the gimbal
answers with a `RESPONSE_SET` from src 9 echoing `[param id][value]`, and a read-back GET confirms it. (The app's
helper is named `numberTo2BytesBigEndian` but calls `numberToBytes(false, ...)`, which is little-endian, and the
decoder is little-endian too; confirmed on the wire: `0d 12 00` is 18.) `tools/feiyu` builds these with
`build(2, CmdType.GET|SET, 32, ...)`.

Joystick settings on this unit, read live: param 13 (yaw/"course" speed) = **18**, 12 (pitch speed) = **18**,
11 and 10 (yaw / pitch reverse) = **0**. The app's slider is 1-100 and shows value + 1, so the stored range is
0-99: this unit ships at under a fifth of full scale. Setting 13 to 36 turned yaw 15.9° in a 1 s full-stick burst
versus 9.5° at 18, and setting it back to 18 was confirmed by read-back. Full curve for a 1 s full-stick burst: 18 → 9.3°, 36 → 15.9°, **45 → 19.2° (a true ×2)**, 54 → 22-25°. The gimbal can take a moment to commit a write: reading it back 0.3 s later once returned the old value, so read back with retries. The setting does **not** change roll
speed (same roll burst: 16° at 18, 15° at 36).

**The joystick command itself saturates at 255**: a 1 s yaw burst at 510 (frame built with `joystick(..., cap=510)`)
turned the gimbal 9.58° versus 9.49° at 255. So the app's clamp is the gimbal's limit, and the only way to a higher
top speed is the stored speed setting above.

Roll velocity: at `roll_enable = 1` and value 70 the gimbal moves about 25-30°/s and **coasts about 8-9° after the
last command** (stopped sending at +7°, ended at −1°). The earlier "overshoot 3-8°" figures in the findings log
were confounded by the ±25° travel limit and should not be used.

### Follow modes [app]

`follow_mode` (GIMBAL_STATE byte 16; set with FOLLOW_MODE, id 50/54): `0` LOCK, `1` COURSE_FOLLOW,
`2` COURSE_PITCH_FOLLOW, `3` THREE_AXIS_FOLLOW, `4` LOCK_PLUS_R, `5` COURSE_FOLLOW_PLUS_R,
`6` COURSE_PITCH_FOLLOW_PLUS_R, `7` THREE_AXIS_FOLLOW_PLUS_R. The SCORP Mini 3 Pro config lists
modes 0-4. "+R" = roll is user-controllable. Cmd 93 on axis 1 and the cmd-115 gyro stream both did
nothing to roll in mode 3 (see 02-findings, session 3).

FOLLOW_MODE set: SET, dest 2, cmd 50, data `[mode u8]` (verified: 3 → 4 confirmed by telemetry, no reply frame; `tools/set_mode.py`). (Cmd 49 is RESTORE_THE_DEFAULT_SETTINGS: never send.)

### Relative rotate / phone-gyro, cmd 115 [app]; tested, no effect on roll in mode 3

SET, dest 9 (as the app sends it; default 0), data `[course s16][roll s16][pitch s16][flag u8]`,
tenths of a degree, offsets from where following began, flag 1 = active, all zero = end. The app
streams it at sensor rate. `tools/gyro_offset.py` (dry run by default, experimental). **Tested twice from neutral: no motion. One earlier run from a hand-displaced pose saw an unexplained
swing (roll to 0, yaw −19°); not reproduced. Roll is not commandable this way in follow mode 3.**

### Other useful commands [app]

Full table (90 ids) in `tools/feiyu/ids.json`. Those relevant to this project:

| Id | Name | Notes |
|---|---|---|
| 14 | `CONTROL_JOYSTICK` | above |
| 113 | `MOTION_CONTROL` | PUSH to gimbal A, data `course s16, roll s16, pitch s16`; semantics (angle vs. rate) **[open]** |
| 93 | `ROTATE_SPECIFIED_ANGLE` | go to an angle |
| 115 | `ROTATE_RELATIVE_ANGLE` | turn by an angle |
| 51 / 50 | `USE_MODE` / `FOLLOW_MODE` | working mode |
| 38 / 33 / 71 | `FIRMWARE_VERSION` / `DEVICE_INFO` / `DEVICE_DETAIL_INFO` | read-only GETs |
| 63 | `TAKE_PHOTO` = `DIGITAL_CAMERA_CONTROL` | camera shutter/record via the gimbal |
| 80 | `KEY_FUNCTION_EVENT` | pushed when a physical key is used |
| 156 / 155 | `BLE_CAMERA_CONNECT` / `BLE_CAMERA_SWITCH` | gimbal ↔ camera BLE link |
| 137 | `USB_CTRL_CAMERA` | gimbal ↔ camera over the Type-C cable |
| 31 / 32 | `SYS_PARAMS` / `USER_PARAMS` | read/write settings by param id (`UserParamId` has 30) |
| 52 / 49 | `GIMBAL_RESTART` / `RESTORE_THE_DEFAULT_SETTINGS` | **do not send casually** |
| 40 | `GYRO_CALIBRATION` | **do not send casually** |
| 16–19, 66, 162 | firmware update | **never send** |

GET frame format, e.g. `FIRMWARE_VERSION` to gimbal A: `a5 5a 03 00 26 40 00 00 00 2f 73`.

### Handshake, keep-alive and "activation" [app]

- **No keep-alive found.** The M3P config has no `appStatus` property, which is what gates the
  app's periodic status push on other models. The BLE layer only enables notifications on
  `ff02` and writes to `ff01`. `BLUETOOTH_HEARTBEAT` (153) is defined but I found no sender
  for it. The gimbal streams telemetry with nothing sent.
- **Product activation exists, and I do not know whether it gates control.** The UI
  (`ConnectViewModel.setAvtive`) does a warranty-style registration: GET `ACTIVE_STATUS`
  (cmd 126), and after a call to FeiyuTech's server that includes the phone's location it
  SETs `ACTIVE_DEVICE` (cmd 125, to dest 9 = USB hub, one byte, default `01`). It also reads
  the serial number (id 121) and product UUID (id 118) from dest 9. Nothing in the code I
  read makes joystick control conditional on the result, but I did not trace every path.
  **Settled for control:** a rotate command moved this unit with no activation step from us
  (session 3). Do not send `ACTIVE_DEVICE`: it is a vendor registration, not something this
  project needs to do.

## Provenance and caveats

- The APK came from a third-party mirror (`d.apkpure.net`, sha256
  `9e4caab88b8ef574d7a0262181abc6e0d66f32dee600215a63397c80cf75acee`) because the vendor
  site links only to app stores. It has no v1 signature block, so `keytool` could not check
  the signer. It was **only unzipped and decompiled, never installed or run**, and the
  results check out against live traffic from the real device, which is the check that
  matters here.
- Reverse engineering a vendor's app for interoperability with hardware you own is the
  purpose here. No vendor code is copied into this project; `tools/feiyu/protocol.py` is an
  independent implementation of the wire format.
- `decompiled/`, `apk/` and `env/jadx/` are gitignored. To reproduce: `env/setup.sh`, then
  download the APK, then
  `toolbox run -c dev env/jadx/bin/jadx --no-res -j 4 -d decompiled/scorp apk/feiyu-scorp-1.5.12.apk`.
  Assets (JSON configs) are read straight from the APK zip.
- Not decompiled yet: **Feiyu ON** (phone-mounted app, may expose extra commands), the
  `com/feiyutech/f4` UI layer that maps buttons to `KEY_FUNCTION_EVENT`, and the camera
  control (`DIGITAL_CAMERA_CONTROL`) payloads for Sony.
