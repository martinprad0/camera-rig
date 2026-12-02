# Findings log

Newest last. Each entry says what was done, what was measured, and what it changes.

## Session 1 — 2026-09-21: first contact, read-only

**Done.** Enumerated the GATT table from BlueZ's cache (`tools/gatt_dump.py`), then read
every readable characteristic and listened on every notifiable one for 15 s
(`tools/gatt_probe.py`). **Nothing was written to the gimbal.** The gimbal was already
paired and connected to this PC.

**Established.**

1. Custom interface is service `0xFFFF`: `ff01` write-without-response, `ff02` notify.
2. `ff02` streams unprompted at ≈10 Hz. Frames start `a5 5a` and end with CRC-16/XMODEM
   over the bytes after the magic, little-endian. Verified on all captured frames.
3. Two frame types seen: a 28-byte varying one and a 14-byte static one; notifications
   can hold both back to back, so parse by frame, not by notification.
4. The HID service is a full mouse + keyboard + consumer-control + a 127-byte vendor
   output report. The OS already treats the gimbal as a mouse and keyboard.
5. This unit's protocol is **not** the Nordic-UART protocol of the only public
   reverse-engineering effort (Feiyu G5). Framing and checksum are shared; transport
   and message contents are not.
6. FeiyuTech publishes no protocol documentation.

**Corrections to my own process.** A first run of the GATT dump hung because a stray
`cat` in the command waited on stdin, and left an empty `/tmp/x` that was then
deleted. Nothing to do with the device.

**Open, in the order I would attack them.**

- [ ] Capture the official app's traffic (HCI snoop log) — needs the phone. Gives command
      IDs, the `ff01` format, and whether a handshake is needed.
- [ ] Watch `ff02` while moving the gimbal by hand and pressing each control, to find
      which bytes of frame A are angles versus counters. Passive; can do next.
- [ ] Watch `/dev/input` events (`evtest`, needs root or the `input` group) while pressing
      each physical control, to map HID reports to controls.
- [ ] Find out whether the gimbal accepts two centrals (PC + phone) at once.
- [ ] Decompile Feiyu ON / Feiyu SCORP for the command writers.

## Session 2 — 2026-09-21: decompiling the vendor app

**Done.** Downloaded Feiyu SCORP 1.5.12 (see provenance in `03-decompiled-protocol.md`),
installed a JDK in the `dev` toolbox and jadx under `env/jadx`, decompiled it (6,861 Java
files) and read the gimbal library. Wrote `tools/feiyu/protocol.py` (codec) and
`tools/decode_capture.py`, and checked them against the session-1 capture. **Still nothing
written to the gimbal.**

**Established.**

1. This unit is `SCORP_M3P`, `protocolType 2`, the **AK** protocol. The app's asset file maps
   `FY_SCORP_M3P_*` to `ffff/ff01/ff02`, the exact GATT layout measured in session 1.
2. Frame: `a5 5a | src | dest | cmd:u16 (type<<13 | id) | msg | len:u16 | data | crc16`.
   All 228 captured frames parse with **0 bad CRC** and re-encode byte-identically.
3. My session-1 field reading was misaligned (length "byte" was the command id). Corrected in
   `01-protocol-notes.md`.
4. The telemetry is `GIMBAL_STATE` (pitch 4.00°, roll 0.00°, yaw −5.88°, battery 4/4) plus a
   `USB_CAMERA_CONNECTION_STATE` push from the USB hub.
5. Joystick control is `CONTROL_JOYSTICK` (id 14): a velocity command, ±255, sent every 30 ms,
   followed by 1 s of explicit zeros. 90 command ids are tabulated in `tools/feiyu/ids.json`.
6. No keep-alive found. There is a vendor "activation" flow; whether it gates control is open.

**A wrong claim caught before it shipped.** I first wrote that `ACTIVE_DEVICE` and the
heartbeat were unreferenced in the app. A proper grep showed `ACTIVE_DEVICE` is used (product
registration). Fixed in `03-decompiled-protocol.md`.

**Angle fields respond to motion.** After the gimbal was repositioned by hand, a second passive
capture (`results/gatt-probe-20260921-111643.jsonl`, 96 frames, 0 bad CRC) read pitch 0.00°,
roll 0.00°, yaw −0.26° ±0.1°, versus 4.00° / 0.00° / −5.88° earlier. So bytes 1–6 of
`GIMBAL_STATE` do track the physical pose. Axis sign is still unknown: a return to zero does
not show which direction is positive.

**Open, in order.**

- [ ] Read-only GETs over `ff01` (`FIRMWARE_VERSION`, `DEVICE_INFO`, `ACTIVE_STATUS`, `SN`) and
      check the responses parse. (Rotate-to-angle was sent first at the user's request; see session 3.)
- [ ] Watch `GIMBAL_STATE` angles while turning the gimbal by hand to confirm axis, sign, zero.
- [ ] First joystick test: camera **removed**, gimbal on the bench, one small value for a
      fraction of a second, then the zero frame. Establishes sign convention.
- [ ] Trace `KEY_FUNCTION_EVENT` (id 80) and map physical keys; compare with the HID reports.
- [ ] Decompile Feiyu ON for commands SCORP omits; trace `DIGITAL_CAMERA_CONTROL` for Sony.

## Session 3 — 2026-09-21: first command sent

**Sent.** One `ROTATE_SPECIFIED_ANGLE` (cmd 93): `a5 5a 03 02 5d 20 00 03 00 00 7c fc 2b 09`,
i.e. SET, dest 2, axis 0 (yaw), −900 tenths of a degree, via `tools/rotate.py --deg -90 --go`.
Log: `results/rotate-20260921-112150.jsonl`. This was the first write ever made to the gimbal.

**Result: it works first try.** Yaw went −0.26° → −11.4 → −43.9 → −78.0 → −88.2 → −89.7 → **−90.00°**
in about 3.3 s, a smooth ease-in/ease-out, and stayed put. Established:

1. The command format, `ff01` write-without-response, dest 2 and the ×10 units are all correct.
2. **No handshake, activation or authentication was needed.** The gimbal moved for an unpaired,
   never-registered-by-us client. This closes the "does activation gate control?" question for
   this unit.
3. The target is **absolute**: a relative −90° from −0.26° would have ended at −90.26°, and it
   ended at −90.00°.
4. The gimbal answers with a frame of type **PUSH**, cmd 93, src 2, data `[axis][status]`
   (status 0 = OK), not a RESPONSE_SET. **Its timing is not reliable**: it arrived 0.11 s after
   sending in the first yaw run but ~2.6 s later (at arrival) in the next two. Use the telemetry
   to decide when a move is done, not this frame.
5. Afterwards `follow_mode` read **3** (it was 0). The same value showed up earlier when the gimbal
   was at yaw −90°, pitch 88° before I had sent anything, so 3 seems to be what the gimbal reports
   while holding a set target angle. Not yet mapped to a name.

**Not established:** the physical direction of negative yaw (left or right as seen by the
operator). Telemetry and command agree with each other, which does not tell us that.

**Yaw direction and return.** The operator reports that **negative yaw turns left** (as when
turning one's head to look left). Yaw was then commanded back to 0: −90.08° → +0.00° in about
2.8 s (`results/rotate-20260921-112414.jsonl`).

**Pitch +90° stopped at +88.00°.** `--axis pitch --deg 90` (frame `a5 5a 03 02 5d 20 00 03 00 02 84 03 d3 e3`,
`results/rotate-20260921-112428.jsonl`) moved 0 → 17 → 52 → 84 → **88.00°** and held there. The
gimbal reported the move as finished with status 0 (OK), so the acknowledgement does **not** flag
that the target was clamped. 88.00° is also exactly what the telemetry read when the gimbal was
positioned by hand earlier, so **+88° looks like a firmware pitch limit in this direction**, not a
fault. Whether +pitch is physically *up* is for the operator to confirm. `rotate.py` now reports
"settled short of target" instead of waiting out the timeout.

**Pitch back to 0 stopped at −1.00°.** `--axis pitch --deg 0` (`results/rotate-20260921-112637.jsonl`)
went 88° → −1.00° and held, 1° short. Yaw returns landed on target to 0.01°, so this is a
~1° pitch offset in this pose, not a limit (nothing stops at −1°). Cause unknown; it may be the
camera balance or the gimbal's own zero reference.

**Roll +30° did not move, by two routes.** Both times the gimbal stayed at roll 0.00° and sent
no reply frame at all (unlike yaw/pitch, which answer with a cmd-93 push):

1. `ROTATE_SPECIFIED_ANGLE` (cmd 93) axis 1 (`results/rotate-20260921-112650.jsonl`). The app
   never uses cmd 93 for roll; only axes 0 and 2 appear anywhere in it.
2. `ROTATE_RELATIVE_ANGLE` (cmd 115), the phone-gyro path: SET, dest 9,
   `[course s16][roll s16][pitch s16][flag u8]` in tenths of a degree, streamed at 20 Hz for 3 s
   (59 frames) then the app's end frame `[0,0,0,0]` (`tools/gyro_offset.py`,
   `results/gyro-20260921-112832.jsonl`). No movement, no reply.

**Probable cause: the follow mode.** The app defines `follow_mode` 0 LOCK, 1 COURSE_FOLLOW,
2 COURSE_PITCH_FOLLOW, **3 THREE_AXIS_FOLLOW**, **4 LOCK_PLUS_R** (5–7 are further "+R" variants
this model does not list). "+R" is the roll-controllable family. The gimbal has been in mode 3
since the first rotate, and roll is not driven in it. This is a hypothesis; the test is to switch
to mode 4 and repeat. Note also that mode 0 was reported at rest before any command and mode 3
afterwards, so a rotate seems to change the mode itself; not yet understood.

**AI power off did not unlock roll, but it shows in the telemetry.** With the operator's "AI power"
switched off, roll +30° was retried by both routes (`results/rotate-20260921-113300.jsonl`,
`results/gyro-20260921-113310.jsonl`): still roll 0.00°, still no reply frame. Not the AI module.
The telemetry did change: `task_type` 6 → 0 and the peripherals mask `0x2024` → `0x2020` (bit 2
cleared). The app labels bit 2 "focus follower B", but it tracked the AI switch, so on this model it
looks like the AI-module-present flag (one observation). Pitch also drifted −1.00° → 0.00° by
itself during the gyro run. The follow-mode hypothesis (mode 3 vs the "+R" modes) stands untested.

**After a restart, and a manual roll to the right: sign found, roll still not commandable.**
Passive read: pitch +4.00°, **roll +21.00°**, yaw +0.17°, follow mode still 3 (so the restart did not
return it to 0). **Positive roll = roll to the right** as the operator sees it (their manual roll to
the right read +21°). Then:

- cmd 93, axis 1, +30° (`results/rotate-20260921-113503.jsonl`): no movement (held at +21.00), no reply.
- cmd 115 gyro stream, roll offset +9° for 3 s (`results/gyro-20260921-113514.jsonl`): **unexplained
  motion.** Roll went +21.00 → 0.00 and yaw +0.17 → **−18.98** within ~1 s of the stream starting,
  then stayed still after the end frame. Neither matches the command (a +9° roll offset, no yaw).
  **Cause not established.** Two readings, not distinguished: (a) the gimbal reacted to cmd 115,
  e.g. by snapping to the reference attitude of a "following" session that starts at the moment of the
  first frame (roll 0, yaw where the handle points) rather than applying our offset to the current
  pose; (b) the operator moved the gimbal by hand during the run. Any repeat should be with hands
  off and the gimbal watched. Until then, **cmd 115 is not safe to treat as predictable.**

**Operator confirms they did not touch the gimbal; the gyro run repeated from neutral does nothing.**
With everything set back to neutral by hand (pitch −1.00°, roll 0.00°, yaw 0.00°, steady) the same
`gyro_offset.py --roll 9` run (`results/gyro-20260921-113704.jsonl`) produced **no motion at all**
(roll 0.00° throughout, yaw drift 0.17°). So cmd 115 does not apply a roll offset in this state, and
the earlier roll 21→0 / yaw −19° swing is **not reproduced by the command**. It happened when the pose had
been displaced by hand (roll +21°, pitch +4°); the likeliest reading is that something unrelated to our
offset (the gimbal settling back after a manual displacement, or the gyro frames waking it) moved it,
but the data do not distinguish these. Still unexplained; not proven to be caused by cmd 115.

**Follow-mode set, prepared not sent.** From the app: SET, dest 2, cmd **50**, one data byte = mode.
Mode 4 (LOCK_PLUS_R): `a5 5a 03 02 32 20 00 01 00 04 <crc>`; do not confuse cmd 50 with cmd 49
(RESTORE_THE_DEFAULT_SETTINGS), which sits beside it in the app and must never be sent.

**Direction of +pitch (up?) is still unconfirmed.** Positive roll = right is now known (above); see session 4 for how roll is driven.

## Session 4 — 2026-09-21: roll works, through the joystick, in follow mode 4

**Follow mode set (cmd 50, `tools/set_mode.py 4 --go`).** `a5 5a 03 02 32 20 00 01 00 04 5a 73`:
telemetry went from mode 3 to **4 (LOCK_PLUS_R)** within the 4 s watch, with no movement and no reply
frame (`results/mode-20260921-113922.jsonl`). Setting the mode is confirmed to work.

**In mode 4 both position commands still ignore roll**, so mode alone was not the fix:
cmd 93 axis 1 → +30° (`results/rotate-20260921-113932.jsonl`) and the cmd-115 gyro stream with roll
+30° (`results/gyro-20260921-113941.jsonl`) both left roll at 0.00°, with no reply.

**Roll is a joystick function.** In the app the control screen has an `isControlRoll` toggle: the
on-screen joystick's horizontal value is sent as `course` with `roll_enable = 1`. Reproduced with
`tools/joystick.py --course 60 --enable-roll --go --seconds 1` (`results/joystick-20260921-114047.jsonl`):

- Roll went 0 → −1 → −9 → −17 → −24 → **−25.00°** (30 frames at 30 ms, then the app's stop sequence)
  and **held** after the stop. Yaw stayed put; pitch drifted +4°.
- **A positive `course` value rolls LEFT (roll angle decreases). Positive roll angle is RIGHT** (the
  operator's manual roll to the right had read +21°). So rolling right needs a negative value.
- About 25°/s at value 60. It is a velocity command; the position stops where you stop.
- **Overshoot after stopping varied: ~8° in the first burst, ~3° in the closed-loop run** (stopped at +22°,
  ended +25°), so the lead needs to be adaptive or small.
- **Dead band:** value 40 sent for 6 s (176 frames) moved nothing (`results/joystick-20260921-114137.jsonl`); 60 works.
  The threshold lies between 40 and 60 (not narrowed further).

**Closed-loop roll to +30° (`--roll-to 30`, `results/joystick-20260921-114123.jsonl`).** From −25° the
tool drove 50° in about 2.4 s and stopped at **+25.00°**, 5° short (it stops early by `--lead`). A
follow-up nudge at value 40 did nothing (dead band), leaving roll at +24.00° (pitch +3°). Reaching an exact
angle needs a short pulse at ≥ 60 followed by a settle-and-check loop; not done yet.

**State left behind:** follow mode **4**, roll +24°, pitch +3°, yaw +0.08°.

## Session 5 — 2026-09-21: the PS2 pad remote

> **Moved.** The remote and pad tools named below (`tools/gimbal_remote.py`, `tools/pad_learn.py`,
> `tools/feiyu/pad.py`, `docs/04-pad-remote.md`) now live in `../remotes/` (`gimbal/gimbal_remote.py`,
> `tools/pad_learn.py`, `common/pad.py`, `docs/01-gimbal-remote.md`); their logs moved to its `results/`.
> This project keeps the gimbal protocol and tools; the remote imports `tools/feiyu/protocol.py` from here.

**Roll limit, and a correction.** The operator believes roll is limited in both directions. The data
agree: both roll runs ended at **exactly ±25.00°** (−25.00° after the open-loop burst, +25.00° after the
closed-loop run). In session 4 I explained the gap between where I stopped sending (−17°, +22°) and where
it ended as "overshoot that varied between 8° and 3°". **That explanation was wrong or at best unproven:**
both endings are the same number, which is what a travel limit looks like. Read roll as limited to about
±25°, and the "overshoot" figure as unmeasured. Likewise pitch stopped at +88.00° in both directions of
evidence. Consequence: a target of ±30° roll is unreachable, so the 24° reading was the limit, not a failure.

**Pad mapping learned** (`tools/pad_learn.py`): L2 292, R2 293, L1 294, R1 295, Select 296, Start 297;
left stick `ABS_X`/`ABS_Y`; right stick `ABS_Z`/`ABS_RZ`; all axes 0-255. L2/R2 are **digital**. The pad
must be in analog mode or the sticks are silent (this cost two failed runs; the tool now says so).

**Joystick signs measured** (roll flag off): `+course` turns yaw **right** (+1.4° for 80 × 0.5 s, +4.5° for
120 × 1 s); `+pitch` value raises the pitch angle (+6° for 120 × 1 s). Between those runs the gimbal
changed **on its own** from follow mode 4 / roll +24° to mode 0 / roll 0°, so the mode is not sticky: something
(power cycle, or the gimbal itself) resets it.

**Remote built and run live** (`tools/gimbal_remote.py`, `docs/04-pad-remote.md`): preview mode first (no
motion), then 45 s live. Every mapped direction matched the telemetry (yaw 177/186, pitch 63/74, roll 17/17),
follow mode was set to 4 at start and restored to 0 at the end, and the gimbal ended at yaw +30.5°, roll 0°,
pitch −1°. A bug found and fixed in preview: raw stick value 255 scaled to 1.008 and produced 259; now clamped.

**Not recorded:** the operator has not yet said whether stick-up physically tilts the camera up.

## Session 6 — 2026-09-21: stick speed, roll recentre, and moving the pad code out

**The controller code left this project.** At the operator's request the pad reader, learn tool, gimbal remote and
its doc moved to `../remotes/`, and the Sony pad remote moved there too, so the camera and gimbal projects are
isolated from each other and from the pad. The remote imports `tools/feiyu/protocol.py` from here; nothing here
imports it back. `tools/feiyu/protocol.py::joystick()` gained an optional `cap` argument (default 255, the app's clamp).

**The joystick command saturates at 255.** To double the stick speed I first tried bigger values: a 1 s yaw burst at
255 turned the gimbal 9.49°; at 510 it turned 9.58° (`speedtest`, a throwaway script). So the gimbal clamps at the app's
limit.

**The joystick speed is a stored setting, and it was low.** User params 13 (yaw) and 12 (pitch) read **18** (stored range
0-99). Read-only GETs of 13, 12, 11, 10 returned `12 00`, `12 00`, `00 00`, `00 00` (little-endian; reverse flags off).
Setting 13 to 36 and repeating the burst turned yaw **15.9°** (×1.67 over 1 s); the original 18 was restored and
confirmed. Writing user params is the second kind of state change made to this gimbal, after the follow mode.

**Roll speed is independent of that setting** (same roll burst: −16° at 18, −15° at 36), so the recentre calibration
holds with the boost on.

**Roll coasting measured properly.** Returning from +25° with a stop margin of 8°: stopped sending at ~+7°, ended at
**−1°**, i.e. about 8-9° of coasting at roll speed 70. This replaces session 4's "overshoot 3-8°" figure, which was
confounded by the ±25° limit. It also explains why "+18° with a 3° margin" ended at exactly +25°: about +15° plus the coast.

**Remote updated** (in `../remotes/gimbal/gimbal_remote.py`): `--speed-boost` (default 2) sets params 13/12 to
double their stored value on start and restores them on exit, verified by read-back (`18 -> 36 ok`, `restoring ... to 18: ok`);
L2 + R2 together latch a roll recentre (closed loop on the telemetry, 8° stop margin). The first live run confirmed the
mode and speed set/restore, but the **pad sent no events for the 50 s**, so the L2+R2 path has not been seen working.

**Follow-up, pad run (`remotes/results/remote-20260921-121545.jsonl`).** L2+R2 recentre worked from both sides: +25° → settled +0.0°, −25° → settled +4.2°. Yaw at full stick with the boost at 36 measured a mean 12.3°/s versus 7.6°/s before (×1.6), which is why the default boost became 2.5 (stored 45): a direct burst test gave 9.3° / 15.9° / 19.2° / 22-25° for stored speeds 18 / 36 / 45 / 54. The pitch write reported "NOT CONFIRMED" in that run because the read-back came too soon after the write; the read-back now retries and both axes confirm.

State left behind: follow mode 0, joystick speeds 18/18 (both restored and read back), roll about −4°, yaw about +63°.

## Sources

- FeiyuTech, SCORP Mini 3 Pro product page — https://www.feiyu-tech.com/feiyu-scorp-mini-3-pro/
- FeiyuTech, Smart Remote page — https://www.feiyu-tech.com/control/
- `solar2ain/feiyu-bluetooth-control` (Feiyu G5, `docs/protocol.md`, `docs/research.md`) —
  https://github.com/solar2ain/feiyu-bluetooth-control
- Feiyu SCORP 1.5.12 APK, via d.apkpure.net (decompiled locally, not installed).
- Manuals at manuals.plus and device.report returned HTTP 403; the user manual has not
  been read. Getting the PDF from FeiyuTech's download page is a cheap next step.
