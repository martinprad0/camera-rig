# The gimbal remote

`gimbal/gimbal_remote.py`: drive the SCORP Mini 3 Pro from the PS2 pad. Imports the gimbal protocol from
`../scorp-gimbal/tools/feiyu/protocol.py`; everything about how the protocol was found and verified
is in that project's `docs/03-decompiled-protocol.md` and `docs/02-findings.md`.

## Mapping

| Control | Does | Notes |
|---|---|---|
| Left stick X | yaw | proportional; right = right |
| Left stick Y | pitch | proportional; stick up = pitch angle +. Operator confirmed the mapping is correct |
| L2 / R2 | roll left / right | **digital**: fixed speed while held (`--roll-speed`, default 70) |
| **L2 + R2 together** | **recentre the roll** | drives the roll back towards 0, then stops; see below |
| L1 | dead-man | only with `--deadman`: motion only while held |
| Start | quit | as in the Sony remote |

Stick response: 15 % dead zone, then a power-1.5 curve, so small deflections give fine control. Full
deflection sends the app's maximum, 255.

## Run

    python3 gimbal/gimbal_remote.py                       # PREVIEW: reads the pad, sends nothing
    python3 gimbal/gimbal_remote.py --go                  # live
    python3 gimbal/gimbal_remote.py --go --deadman        # only moves while L1 is held
    python3 gimbal/gimbal_remote.py --go --speed-boost 1  # leave the gimbal's speed setting alone (--keep-speed also works)
    python3 gimbal/gimbal_remote.py --delay 6 --seconds 45   # time to get ready / auto-quit

The pad must be in **analog mode** (see `00-pad.md`).

## What it does to the gimbal

- Every 30 ms one `CONTROL_JOYSTICK` frame `[roll_enable][course][pitch]`, the app's own rate. With
  `roll_enable = 0`, `course` is yaw velocity; with `roll_enable = 1`, `course` is **roll** velocity
  (positive = roll left).
- **Follow mode.** Roll needs follow mode 4 (LOCK_PLUS_R), so on `--go` it sets mode 4, and on exit it leaves the
  gimbal in **LOCK (0)** whatever mode it found (changed 2026-09-30: the gimbal is always meant to be in lock mode;
  it used to restore the found mode, e.g. COURSE_FOLLOW). `--keep-mode` skips both. Verified by read-back: 0 → 4 → 0.
- **Joystick speed (new).** See below. Set on start, restored on exit, verified by read-back.
- After the last input it sends the app's stop sequence: zeros for 1 s, roll flag kept for the first 14
  frames. When idle it sends nothing.
- Ctrl-C, SIGTERM, Start or a pad error all run the stop sequence, then restore the speed and mode.
- Without `--go` nothing is sent and the gimbal is never connected to.

## Doubling the stick speed

The stick was too slow. The measured yaw rate at full deflection was about **7.6°/s** (pitch about 9°/s).
The command cannot simply be made bigger: the app's ±255 is where the gimbal **saturates** (a 1 s yaw burst at
510 turned it 9.58°, the same as 255's 9.49°). The lever the app itself uses is a stored setting on the
gimbal, **joystick speed**: user param 13 (yaw) and 12 (pitch), a value 0-99 (the app's slider shows value + 1
over 1-100). This unit ships at **18** for both.

`--speed-boost` multiplies both on start and restores the originals on exit. **The default is 2.5, not 2**, because
doubling the *setting* does not double the *speed* (a fixed ramp-up time is not scaled). Measured, a 1 s full-stick
yaw burst turned the gimbal: 9.3° at 18 (original), 15.9° at 36 (×1.7), **19.2° at 45 (×2.1)**, 22-25° at 54 (×2.6).
So 2.5 × 18 = 45 gives a true doubling. Live, the first run at 36 measured a mean yaw rate at full stick of
12.3°/s versus 7.6°/s before (×1.6), which is what prompted the change. The last live check reported
`18 -> 45 ok` and `restoring ... to 18: ok` for both yaw and pitch. The setting is stored on the gimbal, so if the remote is killed before it can restore it
(power loss, `kill -9`), the gimbal stays boosted until the next run or until the Feiyu app resets it. **Roll speed
is not affected** by these settings (same roll burst: 16° at 18, 15° at 36).

## Recentring the roll (L2 + R2)

Roll is a velocity command with a dead band (values below about 60 do nothing) and no "go to angle" form: the
rotate-to-angle command ignores roll, tested in both follow modes. So the recentre is a small closed loop on
the telemetry: while both buttons are pressed it drives the roll towards 0 at the roll speed, and **stops sending
when the roll is within a margin of 0**, because the gimbal coasts after the last command. Measured at roll speed 70:
it coasts about **8–9°** (stopped sending at +7°, ended at −1°), so the margin is 8° (scaled with `--roll-speed`).

Behaviour to expect:

- It lands within a few degrees of 0, not exactly on it: the slowest usable speed is fixed, so it cannot creep
  the last degree. It says "tries" because that is all a velocity-only axis allows.
- It is **latched**: pressing both starts it, and it runs to completion even if you let the buttons go one after
  the other. Until *both* are up, a single leftover button is ignored (not turned into a roll command).
- If the roll starts within the margin of 0 it does nothing ("already within 8 deg"). If it crosses 0 it stops.
  It gives up after 4 s, or if the telemetry goes stale.
- Roll only works in follow mode 4, which the remote sets. The gimbal's roll travel is limited to about ±25°.
- Pitch keeps working while it runs; the stick's X (yaw) does not, because roll and yaw share the `course` field.

**Verified through the pad** (`results/remote-20260921-121545.jsonl`, 50 s): pressing L2 + R2 recentred the roll from
both sides. From **+25°** it stopped sending at +7° and settled at **+0.0°**; from **−25°** it stopped sending at −8° and
settled at **+4.2°**. So it lands within about 4° of zero. The coast is longer going right (~12°) than going left (~8°);
that is one sample per direction, so the margin was not re-tuned. Starting within 8° of zero it does nothing ("already
within 8 deg"), as designed.

## Unconfirmed / known gaps

- The recentre margin is one number for both directions; the data hint at ~8° left and ~12° right.
- Pitch speed under the boost was set and confirmed but not separately measured (the operator's run barely moved pitch).
- No client-side travel limits; the gimbal's firmware clamps (roll about ±25°, pitch +88° seen).
- No re-centre for yaw/pitch, no camera shutter, no speed toggle button yet.
