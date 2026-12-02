# The pad and its adapter

## Hardware

A PS2 DualShock through a USB PSX adapter: `0810:0001`, which USB calls *Dual PSX Adaptor* and evdev
calls *Twin USB Joystick* (a grep for one name will not find the other). It exposes **two identical event
nodes**, one per controller socket (currently `/dev/input/event11` and `event12`); the pad may be on
either, so every reader here listens on all of them. The kernel also creates `js0`/`js1`; nothing here uses them.

Capabilities as the kernel reports them: axes `ABS_X`, `ABS_Y`, `ABS_Z`, `ABS_RZ`, `HAT0X`, `HAT0Y`
(all 0-255, centre ~127) and twelve buttons, codes 288-299. There is **no analog axis for L2/R2**: they
are on/off buttons.

## Codes (measured)

| Control | Code | Source |
|---|---|---|
| Triangle / Circle / Cross / Square | 288 / 289 / 290 / 291 | Sony remote |
| L2 / R2 | 292 / 293 | `tools/pad_learn.py` |
| L1 / R1 | 294 / 295 | `tools/pad_learn.py` |
| Select / Start | 296 / 297 | `tools/pad_learn.py`; Start matches the Sony remote |
| Left stick | `ABS_X` (low = left), `ABS_Y` (low = up) | `tools/pad_learn.py` |
| Right stick | `ABS_Z` = vertical, `ABS_RZ` = horizontal (the reverse of the usual convention on this adapter) | Sony remote |
| D-pad | `HAT0X`, `HAT0Y` (-1 = up on Y) in analog mode | Sony remote |

## The analog-mode trap

In **digital mode** the sticks are silent and the d-pad arrives as `ABS_X`/`ABS_Y`. Press the pad's centre
button so its light comes on to get the sticks. It reverted to digital at least twice during development, so
the gimbal remote checks: if buttons arrive but no stick events, it prints a note saying so.

## Two ways to read it

- `sony/*` uses the `evdev` package, which exists only in the `python` toolbox.
- `common/pad.py` reads `/dev/input/event*` directly (`struct input_event`, 24 bytes on x86-64, fields
  `sec, usec, type, code, value`) and works on the host, which has D-Bus but no `evdev`.

Both read the same events. The device nodes are group `input` with an ACL for the user, so no root is needed.
