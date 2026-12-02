# Protocol notes

**Superseded in part by `03-decompiled-protocol.md`**, which has the authoritative frame
format, decoded from the vendor's own app. This file keeps the wire observations that led
there and the third-party G5 material, with what turned out right and wrong.

## What we saw on the wire [measured]

`tools/gatt_probe.py` enabled notifications on `ff02` and wrote nothing.
Log: `results/gatt-probe-20260921-105159.jsonl` (152 notifications, ≈10 Hz). The gimbal
streams unprompted as soon as notifications are on.

- Frames start `a5 5a` and end in **CRC-16/XMODEM, little-endian, over the bytes after the
  magic** — right, and now confirmed by the app's own `AkSplitter`.
- A notification holds one frame or two back to back (28 B, or 28 + 14 = 42 B), so the ATT
  MTU is ≥ 45 and a reader must reassemble by frame. Right; `Parser` in
  `tools/feiyu/protocol.py` does.
- Only two distinct kinds of frame appear: `GIMBAL_STATE` (28 B) and
  `USB_CAMERA_CONNECTION_STATE` (14 B), decoded in `03-decompiled-protocol.md`.

**Corrected from the first session.** I wrote that the length byte "is not simply the frame
length" and that its meaning was unresolved, and that the first byte after the magic was "a
message class or address". Both were wrong readings of my own: I had the field layout
misaligned. The real layout is `src, dest, cmd:u16, msg, len:u16`. The byte I called length
is the command id (`0x1E` = 30 = `GIMBAL_STATE`; `0x49` = 73 = `USB_CAMERA_CONNECTION_STATE`),
and the first byte after the magic is the *source* address. The G5-based guess that this unit
would be the "AK" family was right, but I had no way to know that until the app confirmed it.

## Third-party G5 research [different model]

Source: `solar2ain/feiyu-bluetooth-control`, a Feiyu **G5** (`FY_G5_E1`), from decompiling
Feiyu ON 3.2.92.

- G5 is the *legacy* ("BeforeAk", protocolType 0/1) family on Nordic UART
  (`6e400001-…`). This unit is AK on `ffff/ff01/ff02`. **Not interchangeable.**
- Same magic and same CRC. Confirmed to carry over.
- Its legacy joystick packet `a5 5a 00 10 05 ff <x s16><y s16> <crc>`, ±2000 range: legacy
  only. On AK the joystick is `a5 5a 03 00 0e 00 00 05 00 <roll><course s16><pitch s16> <crc>`,
  ±255. Its quoted AK shape matches what we derived independently.

## How we got the command side

The plan written after session 1 offered three routes: an HCI snoop capture from the phone,
decompiling the app, and cautious replay. **Decompiling the app worked and needed nothing
from the phone**; see `03-decompiled-protocol.md`. An HCI capture is still worth having later
as an end-to-end check of the first frames we send, but it is no longer the blocker.
