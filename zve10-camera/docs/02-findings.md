# Findings

Measured numbers only. `docs/03-measurement.md` defines how each figure is
taken; follow it, or the entries here will not be comparable.

Rig as of 2026-09-20: Fedora Silverblue 44, kernel 7.2.5-200.fc44, host
libgphoto2 2.5.33, libgphoto2 2.5.34 + `gphoto2` CLI 2.5.28 in the `python`
toolbox, python-gphoto2 2.6.4, python 3.11.15.

**ZV-E10 firmware 2.01** — Sony's latest is 2.03 (July 2026). Every number
below is against 2.01 and must be retaken after updating.

## Open questions

This list is the authoritative one. The `Still open` sections inside each
session below are snapshots of what was unknown *at that time* and are not
maintained; where a later session overturned an earlier conclusion, the
earlier section carries a banner saying so.

Seven of the ten questions this project opened with are answered. They are kept
here with their answers, because the order they were asked in explains the order
the work happened in, and because an answered question is the cheapest way to
stop re-asking it.

| # | Question | Answer |
|---|---|---|
| 1 | Does `gphoto2 --auto-detect` see the body in PC Remote, and does `--summary` report capture capability? | Yes to both, and the surface is wider than Sony documents it: movie recording, focus stepping and zoom are all on it. Session 1. `tools/probe_connections.py` now reports this in one pass. |
| 4 | Does the camera answer PTP/IP from Linux, and what does pairing need? | Yes. Pairing is keyed to the initiator GUID and needs a human press on the body, which is why the timeouts must be patient. Sessions 7–8. |
| 6 | Liveview over A: resolution, fps, latency | 1024×680, 29.96 fps, 9.24 Mbit/s, 33 ms at quality 2. Session 4. |
| 7 | Full-resolution still: shutter-to-file-on-disk | Not answerable as asked — **images cannot be transferred over PC Remote at all**, on any transport (`0x2013`). Session 4, reconfirmed wirelessly in Sessions 7–8. |
| 8 | Instruction latency, A versus C | Sessions 9–10. Reads run 5–6× faster wirelessly, writes 50–200× slower; the battery for the controls that matter while recording is in Session 10. |
| 9 | USB bandwidth: bus or encoder? | The encoder. 9.24 Mbit/s is under 2% of USB 2.0's 480. Sessions 1 and 4. |
| 10 | Wireless liveview throughput | 2.34 Mbit/s / 5.75 fps on Direct, 0.39 / 1.31 on Access Point, and AP's deficit is packet loss rather than bandwidth. Session 8. Not yet compared against Monitor+ in the same room at the same moment. |

Still open, in the order worth answering:

1. What does `v4l2-ctl --list-formats-ext` report in USB Streaming mode — does
   it confirm 1280×720/30 as the only option, or is there anything
   undocumented? **Transport B has never been measured, and it is the largest
   remaining hole in this document.** (Originally question 2.)
2. Is A genuinely exclusive with B? Switch to USB Streaming and confirm the PTP
   interface disappears. `tools/probe_connections.py` reads `bInterfaceClass`
   from sysfs, so this is now a one-command check. (Originally question 3.)
3. **The one that still matters most:** does B-plus-C work — UVC video over the
   cable while commands go over Wi-Fi? Nothing found so far rules it out; the
   two paths share no endpoint. Note that this host allows a single `managed`
   interface, so C costs the home network for the duration of the test.
   (Originally question 5.)
4. How does Direct's 5.75 fps compare with what Monitor+ gets in the same room
   at the same moment? `tshark` is installed for this; it also answers whether
   Monitor+ negotiates a liveview mode we have not found.
5. Firmware is still **2.01** against Sony's 2.03. Every number here must be
   retaken after updating.

## Results — 2026-09-20, transport A (USB, PC Remote)

### Correction: PC Remote *does* expose movie recording

Earlier in this project I recorded, from Sony's Help Guide, that PC Remote is
stills-only and that no documented command arms movie recording. **That was
wrong**, and the probe shows it plainly. The body exposes:

- `/main/actions/movie` — Movie Capture, a writable toggle
- `MovieRecButtonHold` (0xd2c8, rw) — the vendor property behind it
- `Movie Recording State` (0xd21d, ro, range 0–2) — so state is observable too
- `File Format Movie` (0xd241, rw) and `Recording Setting Movie` (0xd242, rw)
  — format and quality are settable over PTP
- `HFRStandby` / `HFRRecordingCancel` (0xd2d5/0xd2d6) — high-frame-rate control

The Help Guide is written around stills, but the PTP surface is considerably
wider than the documentation describes. Not yet triggered live — that writes a
clip to the card, so it needs a deliberate run.

### The camera is fully reachable

`gphoto2` detects it as **Sony ZV-E10 (Control)** on `usb:007,016`, USB 2.10,
interface class 6 (Imaging). Vendor Extension `0x11` — "Sony PTP Extensions".

Device Capabilities read: `No Image Capture, No Open Capture, **Sony Capture**`
— and *that* is the resolution of the much-cited "your camera does not support
generic capture" confusion. Generic capture is genuinely unsupported; Sony
Capture is supported, and `--abilities` lists capture choices **Image, Preview
and Trigger Capture**. Transport A works off the shelf; no patching needed.

About 110 properties are exposed, roughly 60 of them Sony vendor codes
(0xd2xx), including focus stepping, zoom operation, manual-focus adjust in
±7 steps, AE/AWB/FE lock buttons, interval recording, and media status.

### Liveview throughput (n=300, one session)

| | |
|---|---|
| frame | **1024×680** JPEG, 41 KB median |
| delivered | **26.0 fps**, 1.07 MB/s, **8.53 Mbit/s** |
| per-frame latency | min 5.3 ms, median 33.6 ms, p95 57.2 ms, max 99.5 ms |

The headline is the bandwidth: 8.53 Mbit/s is **under 2% of USB 2.0's 480
Mbit/s**. The liveview ceiling is therefore the camera's own encoder and
pipeline, not the bus — so there is no point chasing a faster cable or a
cleaner hub. The latency distribution is long-tailed exactly as expected, and
a mean would have hidden the 99 ms worst frame.

### Instruction latency on the wire (n=300)

`GetDeviceInfo`, raw PTP, bypassing libgphoto2: **min 0.905 ms, median
2.159 ms, p95 5.419 ms, max 9.415 ms**.

That ~2 ms median is the real floor of the control channel.

**Do not measure this with `gp_camera_get_single_config`.** It answers from
libgphoto2's property cache in ~12 µs — two orders of magnitude below a USB 2.0
round trip, and not a measurement of the camera at all. A first run recorded
0.012 ms median and had to be thrown away. By contrast a full
`camera.get_config()` walks every property over the wire and takes **369–830 ms,
median 570 ms** — which matters for design: you cannot poll the whole tree at
frame rate, so a Monitor+-like UI has to read individual properties or lean on
the cache deliberately.

### The ZV-E10 gates all property access behind Sony's handshake

Raw PTP `GetDevicePropValue` **stalls the endpoint** for every property tried —
vendor codes (0xd226) and standard ones alike (0x5005, 0x500A, 0x500B, 0x500E,
0x5013). Only `GetDeviceInfo` answers. So the body requires Sony's SDIOConnect
sequence (0x9201/0x9202/0x9205) before it will serve any property, which is
what libgphoto2's ptp2 driver performs on our behalf.

Consequence: raw-PTP work needs that handshake implemented before it can do
anything beyond `GetDeviceInfo`. Also note a stalled bulk endpoint stays
stalled and poisons the *next* run until `clear_halt` — `raw_ptp.py` now clears
halts on startup and falls back to a device reset.

## Still open

Everything state-changing, which needs a deliberate run: triggering movie
record, a still capture and its transfer time, property-write latency
(`ptp_bench.py propwrite`), then all of transport B and C.

<!-- Template for each entry:

### <date> — <transport> — <what was measured>
firmware: / libgphoto2: / command:
numbers:
conclusion:

-->

## 2026-09-20, later — the body wedges under rapid property writes

This is a real limit of the control channel, found the hard way: **the camera
froze** and needed a battery pull.

Sequence that produced it:

1. `settings_bench.py` performed 27 writes each (25 samples + 2 warmup) across
   13 properties — roughly 350 `SetDevicePropValue` operations in about two
   minutes, including repeatedly toggling `expprogram` between `M` and
   `Movie (P)`.
2. Restoring afterwards, libgphoto2 **segfaulted** (exit 139) immediately after
   setting `expprogram` back to `M`, while reading `f-number`. That left a PTP
   session open and never closed.
3. Subsequent single-property writes began failing to stick: `shutterspeed`
   landed on `1/15` when asked for `1/125`, `whitebalance` stayed on `Daylight`
   when asked for `Automatic`, and one `f-number` attempt returned nothing.
4. The camera then froze — UI unresponsive — while **still enumerated on USB**
   as `054c:0d97`. No host process held the interface; only the passive
   `gvfs-gphoto2-volume-monitor` was running. So this was camera-side firmware,
   not a stuck host claim.

Lessons for every later run:

- **Rate-limit property writes.** Several hundred in a couple of minutes is a
  stress pattern this body is not built for. Insert a delay and keep runs short.
- **Never leave a session open.** The segfault is the dangerous part: the Sony
  driver abandoned an open session mid-transaction. Wrap everything so
  `camera.exit()` always runs, and treat a crash as requiring a camera power
  cycle before the next attempt.
- **Changing `expprogram` is not a safe thing to alternate.** It re-derives the
  exposure triple and it is where the driver crashed. Exclude it from
  write-latency loops.
- **Restore order matters and must respect dependencies.** Program mode has to
  be restored *before* aperture and shutter, or those get re-derived and the
  restore silently fails. The harness restored in dictionary order and got this
  wrong.
- A wedged body still answers `lsusb`. Presence on the bus is not liveness.

### Settings left in the wrong state

Verified restored: `expprogram` M, `focusmode` Manual, `capturemode` Continuous
Shooting Hi, `imagequality` RAW, `imagesize` Large, `aspectratio` 3:2,
`exposuremetermode` Multi, `flashmode` Fill flash, `d247` 1.

**Not restored** — needs setting by hand on the body: `shutterspeed` (left at
`1/15`, was `1/125`), `whitebalance` (left at `Daylight`, was `Automatic`),
`f-number` (final state unconfirmed; was `f/1.7`). `iso` restored to `5000`,
which is what the harness read immediately beforehand, but the first probe of
the session read `2000`, so that one is worth checking too.

## Property write latency (n=25 each, transport A, firmware 2.01)

Metric: `set_single_config` round trip — SetDevicePropValue plus the driver
waiting for the camera to report the new value, i.e. "command applied".

| Property | min ms | median ms | p95 ms | max ms | alternated |
|---|---|---|---|---|---|
| `shutterspeed` | 2.52 | **7.16** | 18.41 | 19.56 | 1/125 ↔ 1/200 |
| `f-number` | 1.61 | **8.68** | 32.91 | 54.40 | f/1.7 ↔ f/1.8 |
| `iso` | 2.03 | **8.97** | 22.52 | 206.50 | 5000 ↔ 6400 |
| `exposuremetermode` | 13.44 | 20.76 | 246.40 | 1262.91 | Multi ↔ Center |
| `imagequality` (file format) | 14.31 | 24.37 | 76.62 | 235.75 | RAW ↔ RAW+JPEG |
| `expprogram` | 14.56 | 25.88 | 110.95 | 114.38 | M ↔ Movie (P) |
| `imagesize` | 10.67 | 26.52 | 218.76 | 379.00 | Large ↔ Medium |
| `capturemode` (drive) | 14.82 | 27.03 | 66.51 | 82.27 | Cont. Hi ↔ Hi+ |
| `aspectratio` | 14.54 | 27.57 | 146.48 | 398.72 | 3:2 ↔ 4:3 |
| `whitebalance` | 16.55 | 29.56 | 110.79 | 181.41 | Daylight ↔ Shade |
| `flashmode` | 18.12 | 29.85 | 73.94 | 91.94 | Fill ↔ Slow Sync |
| `d247` (focus-area candidate) | 14.18 | 34.27 | 59.20 | 107.80 | 1 ↔ 2 |
| `focusmode` | 24.12 | **1440.59** | 1526.08 | 1532.01 | Manual ↔ AF-A |

Two clear clusters, and one outlier:

- The **exposure triple** (shutter, aperture, ISO) is a fast path at 7–9 ms
  median — only ~4x the 2 ms wire floor.
- **Everything else** sits at 20–35 ms, roughly 3x slower. These are settings
  that make the camera reconfigure its imaging pipeline rather than adjust a
  number.
- **`focusmode` is 1.44 seconds** — 160x the exposure triple, and consistent
  (p95 1.53 s, so not a tail artefact). Switching Manual ↔ AF-A re-initialises
  the lens and AF system. Anything interactive must treat a focus-mode change as
  a visible, blocking operation, not a property poke.

The long tails matter: `exposuremetermode` reached 1.26 s and `aspectratio`
399 ms against medians of 21 and 28 ms. Medians alone would have made the
control channel look far more predictable than it is.

### Not exposed on the PTP surface

- **Zebras** — no corresponding node. It appears to be a display-assist feature
  the body does not publish.
- **Focus Area** — no named node. `d247` (choices 0,1,2,3,17,18,19,20) is a
  plausible candidate by shape but is unconfirmed; do not report it as focus
  area without verifying what changes on the body.
- `exposurecompensation` and `colortemperature` read as **read-only** in the
  current state — expected, since exposure compensation is disabled in `M` and
  colour temperature only becomes settable when white balance is set to
  Colour Temperature.

## Not measured — the capture tests did not run

Still capture, 1-second movie, 1-second continuous burst and the 3-frame
2.0 EV bracket were all pre-empted by the freeze. `capturemode` had already
been confirmed to offer `Continuous Bracket 2.0 EV 3 Img.` and the full
Continuous Lo/Mid/Hi/Hi+ range, so the modes exist; only the timings are
missing. Retry after a power cycle, with write rate-limiting in place, and
prefer `capturetarget = sdram` so frames land on the PC and transfer time can
be measured directly.

## 2026-09-20, third session — paced writes, no freeze

Reran with the rewritten `settings_bench.py`: 8 samples per property, 0.25 s
between writes, a 250-write budget, a 6 s watchdog, a health read between
properties, and `expprogram` excluded. **The camera did not freeze.** Pacing was
the fix — the failure before was rate, not any single property.

Two things still went wrong, both instructive.

### libgphoto2 crashes during restore, so restore cannot live in a `finally`

The run completed all 17 properties and printed "restoring", then **died before
writing its restore record** — the second segfault of the day, again in the
restore path. Settings were left changed (`iso` 500, `shutterspeed` 1/200,
`capturemode` Single Shot).

The fix is structural: `tools/restore_run.py` reads the `originals` from a run's
JSON-lines header and restores **one property per child process**, in dependency
order. A segfault then costs one property instead of the whole restore. That
recovered 17/17 on first use. Treat an in-process `finally` as best-effort only.

### Shoot-mode changes are not reversible

Setting `expprogram` back does not undo what it changed. Crossing into
`Movie (…)` or `Movie S&Q Motion (…)` and returning to `M` left the exposure
triple, drive mode and file format all altered, and they stayed altered. Any
harness touching shoot mode has to restore the dependent settings explicitly
afterwards — restoring the mode is not enough.

Related: exposure settings also drift across **session churn**. Running many
short processes that each `init()`/`exit()` the camera appears to perturb
aperture and shutter, which is worth designing around — hold one session open
rather than reconnecting per operation.

### Shoot mode covers all three capture types

`expprogram` exposes 25 choices, including stills `P/A/S/M`, `Movie (P/A/S/M/Scene)`
and `Movie S&Q Motion (P/A/S/M)` — plus Intelligent Auto, Sweep Panorama and the
scene modes. So Picture, Video and S&Q are all reachable over PTP.

| Transition | min ms | median ms | p95 ms | max ms |
|---|---|---|---|---|
| within stills (M ↔ A) | 17.73 | 41.42 | 138.01 | 138.01 |
| stills → movie (M ↔ Movie (M)) | 23.26 | 39.86 | 66.86 | 66.86 |
| movie → S&Q | 15.17 | 44.48 | 127.52 | 127.52 |
| stills → S&Q | 17.82 | **69.25** | 337.49 | 337.49 |

Crossing two category boundaries at once costs roughly what crossing each one
costs — the transitions compose rather than collapse. But none of them is
expensive in absolute terms: a mode change is a ~40–70 ms operation, an order of
magnitude cheaper than a focus-mode change.

### Two properties that are not actually sent

- **Creative Style (0xd240)** timed at **0.10 ms** — far below the 2 ms wire
  floor, so the driver discarded it locally rather than putting it on the bus.
  Expected: Creative Style is locked out while a Picture Profile is active, and
  Picture Profile was set. The value is reported settable but the write is a
  silent no-op. Any timing under ~1 ms in this table means "never reached the
  camera".
- **`d235` (Manual Focus Adjust Enabled)** and **`d25f` (Zoom Setting)** reported
  **read-only** in this state, and `5004` (Compression Setting) was absent from
  the config tree despite appearing in `--summary`.

### Still not exposed

Zebras remain absent from the PTP surface. Focus Area still has no named node;
`d247` writes cleanly at 34.66 ms median but what it controls is unconfirmed.

---

# Session 4 — squeezing the whole surface (2026-09-20 20:50 – 21:20)

No freeze. 25/25 settings restored to the owner's values at the end
(`tools/restore_golden.py`). Battery 36% → 32%. `d251` Device Overheat Status
stayed `0` throughout, including movie recording. 11 frames written to the card.

The full organised writeup is **`docs/04-packages-and-camera.md`**; this section
records what changed in our understanding.

## The tree is bigger than we thought, and the CLI was hiding it

`python-gphoto2` 2.6.4 bundles **libgphoto2 2.5.34**; Fedora's CLI uses 2.5.33
with gphoto2 2.5.28. Node counts on the same body, same cable, minutes apart:
**141** via the Python bindings, **113** via the CLI.

**This corrects an earlier finding.** Session 2 recorded that Focus Area has no
named node and that `d247` was an unconfirmed candidate for it. Wrong: there is
a named `focusarea` node with five choices (Wide / Zone / Flexible Spot: L /
Lock-on AF: Zone / Lock-on AF: Flexible Spot: L), plus its vendor twin `d22c`,
plus a `spotfocusarea` TEXT node that takes `"x y"` and writes in 55 ms — that
last one is tap-to-focus. The CLI simply could not see any of them. `d247`
remains unidentified and is *not* Focus Area.

Also newly visible: `jpegquality`, `dro`, `focusmagnifier`,
`liveviewsettingeffect`, `pcsaveimgsize`, `pcsaveimgformat`, `d223` Date/Time
Set, `d251` Device Overheat Status, `d249` remaining shots, and the
`d26b`–`d276` CustomWB / Settings-Save / FTP families.

Use the bindings, not the CLI, for anything exploratory.

## The first property write after init() is silently discarded

The single most misleading behaviour on this body, and it invalidated a whole
run before it was found. In a fresh session, write #1 never lands — whatever the
property, whatever the value — and #2 onwards land normally:

```
write#1 'Continuous Shooting Hi'           -> NEVER
write#2 'Single Shot'                      -> visible 230 ms
write#3 'Continuous Shooting Lo'           -> visible 595 ms
write#4 'Single Shot'                      -> visible 490 ms
```

Every benchmark here happens to have `WARMUP = 1`, which absorbed it invisibly.
The conditional-unlock run did not, and so reported *seven* properties as "still
locked" when in truth its single gate write had been dropped each time. Fixed by
spending write #1 on a no-op.

## Acceptance is not effect — two latencies, ~100x apart

`set_single_config` returns in 4–15 ms on an idle body, but the value is not
readable for **300–1000 ms**. Written `expprogram=A`, read back `M`.

So the 20–60 ms figures from sessions 2 and 3 are not wrong, but they are
*queueing* numbers: writes issued 300 ms apart land on a body still digesting
the previous one. Idle-body acceptance is 3–5× cheaper. `settle_bench.py` now
reports both, and the table in `docs/04-packages-and-camera.md` is organised
around the distinction.

Consequence for tooling: `restore_run.py` verified with a fixed 0.4 s sleep and
therefore reported false mismatches (5 of 11 on one run). It now polls
`wait_for_event()` and re-reads until the value matches; the same restore then
came back 11/11.

Focus Mode inverts the pattern — accept **1152 ms**, settle **37 ms**. The lens
work is synchronous.

## An invalid choice string is a silent no-op

Setting white balance to `"Color Temperature"` did nothing for an entire run;
the real choice is `"Choose Color Temperature"`. libgphoto2 accepts an
out-of-list RADIO value, returns success, and sends nothing. This is the same
failure class as the Creative Style 0.10 ms ghost write from session 3. Always
compare against the camera's own choice list, and always read back.

## Images cannot be transferred over PC Remote at all

The important negative result, established three independent ways:

* `capturetarget` offers `sdram` and `card+sdram` and **refuses both** — retested
  with the dropped first write accounted for and a 6 s settle window. Only `card`
  takes.
* `get_storageinfo()` fails `[-1]`; `folder_list_files()` returns **0 objects**
  at every depth. The card is invisible in PC Remote mode.
* `d215` Objects in memory stays `0`; no `FILE_ADDED` event ever arrives;
  `pcsaveimgsize` / `pcsaveimgformat` are read-only and do not unlock.

`camera.capture(GP_CAPTURE_IMAGE)` fails `[-1]` for exactly this reason — it
fires the shutter and then cannot fetch the result. So **the liveview stream is
the only image data that crosses the cable.**

## Liveview is the ceiling, and it is the encoder, not the bus

| `d26a` | Resolution | fps | Throughput | % of USB 2.0 |
|---|---|---|---|---|
| 2 (default) | 1024×680 | 29.96 | 9.24 Mbit/s | 1.93% |
| 1 | 640×424 | 30.54 | 3.97 Mbit/s | 0.83% |

30 fps either way — the setting changes resolution only. Under 2% of USB 2.0, so
there is nothing to gain from a faster bus.

## The shutter works; sustained rate does not

`trigger_capture()` is **the only thing that fires the shutter**, 33–66 ms per
call, one frame per call, verified against `d249` remaining shots (4869 → 4858
over the session).

The whole button-emulation family — `d2c1` ShutterHalfRelease, `d2c2`
ShutterRelease, `d2c7` RequestOneShooting — accepts writes, returns success in
19–48 ms, and **does not fire**. Tested press=2/release=1, press=1/release=2, and
half+full combined: the frame counter never moved.

Because the release cannot be held, PC-driven rate tops out around **2 fps**
against the body's 11 fps mechanical burst, and hammering makes it worse:

| Trigger spacing | Sent in 2 s | Frames | Effective |
|---|---|---|---|
| 150 ms | 10 | 4 | 2.0 fps |
| 300 ms | 6 | 2 | 1.0 fps |
| unpaced | 14 in 1.02 s | **1** | — |

And the drive mode does not help: with `Continuous Bracket 2.0 EV 3 Img.`
selected and confirmed, one trigger produced **one** frame, not three.
Bracketing over USB means three separately-metered triggers.

## Movie: 4 ms to command, 3.8 s to obey

| | call | effect (`d21d`) |
|---|---|---|
| Start | 4.0 ms | **3817 ms** |
| Stop | 9.0 ms | **3077 ms** |

A ~1000× gap. Poll `d21d`; the return value tells you nothing.

## Autofocus works via the action node, manual focus does not

`/main/actions/autofocus` — 36 ms to send, `d213` Focus Indication goes
1 (Unlock) → 3 (Focused) at **1024 ms**. Repeat calls while already locked
produce no new transition.

`/main/actions/manualfocus` (range −7…+7) is accepted in 20–35 ms and is
**inert** — `d24c` Focal Position never moves.

## Two properties segfault the driver

`d2dc` AF Area Position and `d2d1` Manual Focus Adjust both crash libgphoto2
with exit 139. Both are RANGE widgets with a degenerate `0.0 .. 0.0 step 0.0`
range. Do not read or write them. Because each conditional case ran in its own
child process, the two crashes cost two cases instead of the run.

## Vendor codes are cheaper than named nodes

Same logical setting, two paths, consistently different cost, because
libgphoto2's named node does extra validation:

| Setting | via named node | via vendor code |
|---|---|---|
| ISO | 9.0 ms (`iso`) | 35.5 ms (`d21e`) |
| Focus Area | 47.3 ms (`focusarea`) | 28.1 ms (`d22c`) |
| Aspect Ratio | 40.5 ms (`aspectratio`) | 29.0 ms (`d211`) |

Note ISO runs the other way — `iso` maps to a different underlying property
(`0xd226`) than `d21e`, so these are not always the same wire operation. For a
tight control loop, measure both paths for the property you care about.

## Zoom is inert on this rig — untested, not unsupported

> **Superseded twice.** Session 5 drove zoom on the prime; Session 14
> drove the kit lens's optical zoom over this same USB cable. The
> conclusion below was drawn from a config-tree read with no write
> attempted, which is the recurring mistake of this project.

`d25b` Zoom Enable Status reads `0`, `d2dd` Zoom Operation has a degenerate
`0..0` range, `zoom` and `focalposition` are read-only. The attached lens has no
power zoom. Nothing about the camera's zoom-over-USB capability was established.

## Still open

* `exposurecompensation` is read-only in `M` and **stays read-only in `P`** —
  it does not unlock as expected. Use `d200` (±3.0 EV, 0.5 EV steps) instead.
* `colortemperature` does not unlock under `whitebalance = "Choose Color
  Temperature"` either. Both may need a gate we have not found.
* `d247` unidentified. `d220`, `d24d`, `d265`, `d266`, `d2de` unidentified.
* `/main/actions/opcode` — arbitrary PTP opcode injection — deliberately untested.
  It is the one node that could reach functionality libgphoto2 does not implement,
  and also the one with no undo.
* Transports B (UVC) and C (Wi-Fi PTP-IP) still unstarted. Firmware still 2.01;
  update to 2.03 before treating any of these numbers as final.

---

# Session 5 — shoot-mode switching and zoom on a prime (2026-09-20 21:35 – 21:45)

Camera restored 27/27 and healthy. Battery 32%. `d251` overheat `0` throughout.

## Yes, a PC can switch Photo / Video / S&Q — confirmed by readback

`expprogram` carries all 25 modes. Verified transitions, each checked against a
fresh read rather than trusting the write's return value:

| Transition | settle |
|---|---|
| `M` → `Movie (M)` → `Movie S&Q Motion (M)` | 939 ms |
| `Movie S&Q Motion (M)` → `M` | 1851 ms |

This supersedes the session-3 shoot-mode numbers, which timed the writes but
never confirmed the readback — and given this body discards the first write of a
session and lags reads by up to a second, "the write returned" proved nothing.
Coming *back* out of S&Q is the slow direction, ~2× the cost of going in.

The irreversibility finding from session 3 stands: the exposure triple, drive
mode and file format do not come back on their own.

## Zoom works on the 25 mm prime — the earlier conclusion was wrong

Session 4 recorded "zoom is inert on this rig — the attached lens has no power
zoom". **That was wrong**, and wrong in an instructive way: the zoom surface was
read while the camera was set to RAW. The zoom a prime lens gets is Clear Image /
Digital Zoom, a sensor crop, and the camera refuses it for RAW because a raw file
cannot be cropped. `d25b` Zoom Enable Status `0` did not mean "no zoom hardware",
it meant "not in this file format".

Switch to stills + **JPEG** and the same nodes change shape:

| Node | RAW stills | JPEG stills |
|---|---|---|
| `d25b` Zoom Enable Status | `0` | **`1`** |
| `d25f` Zoom Setting | `1`, read-only | **`3`, writable** |
| `d25c` Zoom Scale | `1000..1000`, read-only | **`1000..2000` step 100, writable** |
| `d2dd` Zoom Operation | `0..0` | `0..0` (inert either way) |

`d25c` Zoom Scale is the control, in thousandths of a magnification. `d25f`
Zoom Setting sets the ceiling:

| `d25f` | Mode | Range | Magnification |
|---|---|---|---|
| `1` | Optical Zoom Only | n/a on a prime | 1.0× |
| `3` | Clear Image Zoom | 1000–2000 step 100 | 1.0×–2.0× in 0.1× steps |
| `4` | Digital Zoom | 1000–4000 step 100 | 1.0×–4.0× in 0.1× steps |

Writes to `d25c` accept in **2.6–17.7 ms** and settle in **250–840 ms**; the
`d25f` 3→4 change confirmed in **1077 ms**. `capture_preview()` frames differ at
every step (mean |Δ| ≈ 9–10 grey levels against the 1.0× frame), so liveview
reflects the crop. Proof frames: `results/frames/zoom-*.jpg`.

`d25d` Zoom Bar Info is `0x1000000 + n`, *n* = 0–100 across whichever range is
active — a bar position, not a magnification. `d2dd` Zoom Operation is degenerate
in every state tested and must never be written.

**Generalisation worth carrying forward:** on this body a property reading
read-only, or a RANGE reading `0..0`, is far more often *gated by another setting*
than genuinely unsupported. Before recording "unsupported", ask what state would
make the feature legal and re-read there. Zoom is the second case of this after
the dropped-first-write mess.

## Two more segfault recipes, both about rhythm

* **`get_config()` once per node.** A helper that refetched the whole tree for
  each of eight nodes segfaulted every single time. Reading all eight off one
  cached tree has never crashed. Fetch once, read many, refetch only after a
  write.
* **Sessions opened ~1.5 s apart.** Four probe children in quick succession all
  died at exit 139 — *after* successfully applying their gate writes, so the work
  landed and only the reporting was lost. The same code with 5+ s between
  sessions runs clean.

Neither is about a specific property. The driver dislikes bursts of tree reads
and rapid session recycling, which is consistent with the session-2 freeze
(unpaced writes) having been a rate problem too.

## Optical zoom still untested

Only crop zoom was exercised, on a 25 mm prime. A kit lens with real optical zoom
is available and would test whether `zoom` / `d214` / `d2dd` — read-only and
degenerate throughout here — come alive with a power-zoom lens mounted.

---

# Session 6 — the kit lens (E PZ 16-50) (2026-09-20 21:53 – 22:10)

The power-zoom kit lens was mounted in place of the 25 mm prime, to answer the
question session 5 left open: do `zoom`, `d214` and `d2dd` come alive with real
optical zoom?

**Answer: no. With the kit lens mounted, no zoom control works over PTP at all —
and crop zoom, which DID work on the prime, stops working too.** That is the
opposite of what we expected.

## What the lens swap changed

Node count 141 → 143. Two new read-only nodes appeared, both `0`: `d279` and
`d27a` (unidentified, presumably lens capability flags).

| | 25 mm prime | E PZ 16-50 |
|---|---|---|
| `d260` Zoom Type Status | `1` | **`4`** |
| `d25d` Zoom Bar Info (at 1.0×) | `16777216` = `0x1000000` | **`33554432` = `0x2000000`** |
| `focalposition` | `0.0` | **`100.0`** |
| `f-number` choices | f/1.7 … f/16 (15) | **f/3.5 … f/22 (12)** |
| `shutterspeed` choices | 37 | 36 |

So the body *does* detect the power-zoom lens — `d260` and the zoom bar's high
byte both change — and the aperture choice list is genuinely lens-derived, which
is worth knowing: **`f-number` is not a fixed enum, it is rebuilt per lens.** Any
saved-settings tool must resolve an aperture against the mounted lens rather than
writing a recorded string (`tools/restore_golden.py` now does this).

## Every zoom control path, and why each fails

> **Superseded by Sessions 9 and 14.** Every failure below is real, and
> the guess at the end of this section — `SDIOControlDevice` (0x9207),
> a driver limitation rather than a camera one — turned out to be
> exactly right. Zoom works over Wi-Fi (Session 9) and over USB via raw
> PTP on the bulk endpoints (Session 14). Read this as a record of what
> libgphoto2 cannot do, not of what the camera cannot do.

| Path | Result |
|---|---|
| `d25c` Zoom Scale | **writes accepted (2–12 ms), then ignored.** Readback stays `1000.0`, bar never moves. Tried in Movie (M) *and* stills+JPEG, in Clear Image and Digital modes. |
| `d2dd` Zoom Operation | **writes accepted (85–132 ms), lens never moves.** Tried `+1`, `+2`, `−1`, `−2`, `+100`. `focalposition` stayed `100.0` throughout. |
| `zoom`, `d214` | read-only in every state tested |
| `d25f` Zoom Setting | **works** — the one zoom node that does. 794–842 ms |

`d25f` behaving correctly is what makes the rest interesting: it is not that the
zoom subsystem is unreachable, it is that only the *mode selector* is writable.
And the mode selector visibly reshapes `d25c`'s range, proving the camera is
listening:

| `d25f` | Zoom Scale range offered, kit lens | On the prime |
|---|---|---|
| `1` Optical Zoom Only | **1.00× .. 1.00×** (collapsed) | n/a |
| `3` Clear Image Zoom | 1.00× .. **1.50×** (Movie) / 2.00× (stills) | 1.00× .. 2.00× |
| `4` Digital Zoom | 1.00× .. 4.00× | 1.00× .. 4.00× |

The reading that fits all of it: with a power-zoom lens the camera treats zoom as
one continuous bar that **starts with the optical stage**, and expects to be
stepped along that bar by the zoom lever or by Zoom Operation. Jumping straight
to a crop scale with `d25c` is only honoured when there is no optical stage to
traverse first — which is exactly why it worked on the prime and stopped working
here.

`d25f` = `1` collapsing Zoom Scale to `1.00×..1.00×` is consistent: "optical
only" means "no crop available", and the optical part is not ours to drive.

## A new segfault: reading 0xd2dd once zoom is ENABLED

On the prime, `d2dd` Zoom Operation read fine (degenerate `0..0`). With the kit
lens in a state where `d25b` Zoom Enable Status is `1`, **reading `d2dd`
segfaults libgphoto2** — reproducibly, and it killed two probe runs before it was
isolated by bisecting the node list one read at a time.

Writing `d2dd` does not crash. So the rule is: **never read `d2dd`; write it only
blind.** Added to the do-not-touch list. This is a libgphoto2 bug worth reporting
upstream, alongside `d2dc` and `d2d1`.

## Was this ever going to work?

Probably yes, over the wire. Imaging Edge drives power zoom on PZ lenses, and
Sony implements it through `SDIOControlDevice` (0x9207) rather than a plain
`SetDevicePropValue`. libgphoto2 surfaces that as `d2dd` Zoom Operation, and the
`d2dd` path is exactly the one that is broken here — accepted, inert, and fatal
to read. So the likely conclusion is **a driver limitation, not a camera
limitation.** Confirming it means either raw PTP with the Sony SDIOConnect
handshake (`tools/bench/raw_ptp.py` currently stalls on vendor properties because
it deliberately skips that handshake) or watching a working client over Wi-Fi.

## Still open: is zoom position even observable?

`focalposition` read `0.0` on the prime and `100.0` on the kit lens, and never
changed while we tried to drive the zoom. Unknown whether it *tracks* a lens
moved by hand. `tools/watch_lens.py` answers this — read-only, prints every
change while the zoom lever is worked. If the numbers move, only the write path
is missing; if they do not, the body does not report zoom position at all.

## Camera state

24 of 25 settings restored and verified. Two lens-forced exceptions:

* **`f-number` is f/3.5, not f/1.7** — f/1.7 does not exist on this lens. The
  restorer now resolves an aperture against the mounted lens and says when it
  substitutes.
* **`focusmode` is read-only and locked to `Automatic`**, and refused every
  write. It was `Manual` with the prime. This one has to be set on the camera
  body; PTP cannot.

## Session 7 — transport C is real: PTP/IP over Wi-Fi Access Point

The wireless control channel works, end to end, from Linux. Firmware reported
by the body over the air: **2.01**. Camera at `192.168.2.36`, port 15740.

### libgphoto2 cannot be used, and that is not a small detail

Its abilities list contains exactly six PTP/IP-capable entries — Canon EOS
(WLAN), Fuji X (WLAN), Nikon 1 (WLAN), Nikon DSLR (WLAN), Ricoh Theta (WLAN)
and a generic `PTP/IP Camera`. **No Sony.** `Sony ZV-E10 (Control)` declares
port bitmask `4`, USB only. The generic driver reaches the socket and then
fails with `read PTPIPHeader: Connection timed out`.

That timeout is misleading and cost an hour. It is **not** a protocol
mismatch. The camera receives a perfectly standard `Init_Command_Request` and
deliberately withholds its reply until a human approves the connection on the
body. gphoto2 gives up during the approval wait. So the whole of transport C
was reachable all along; what was missing was patience.

### Pairing is keyed to the initiator GUID, and getting that wrong is costly

The camera stores the 16-byte initiator GUID when a pairing is approved, and
answers every other GUID with `Init_Fail` reason 1. The three states are
distinguishable on the wire, which is what makes an unattended pairing watcher
possible:

| Wire behaviour | Meaning |
|---|---|
| silence, socket held open | approval dialog is on screen |
| `Init_Fail` reason 1, immediate | not in pairing state, or unknown GUID |
| immediate close | body busy with an earlier pending request |

The first probe of this body walked five identity variants to see which the
camera preferred, and the last variant used a **random** GUID. The owner's
approval landed on that identity, which could not be reproduced, and the
pairing had to be redone. The GUID now lives in
`results/ptpip-identity.json` and no code path generates a throwaway one.
`tools/ptpip/wait_pair.py` waits out the dialog with a 180 s patience window
instead of a fixed short timeout, because **disconnecting cancels the dialog.**

### Framing bug worth recording

`Operation_Request` carries the operation code as **uint16**, not uint32.
Packing it as 32 bits shifts the transaction id and every parameter by two
bytes, and the camera's response is to say nothing whatsoever — no error, just
silence until the socket times out. Identical symptom to an unapproved
pairing, different cause.

### The surface over the air

`OpenSession` → `SDIOConnect(1)` → `SDIOConnect(2)` →
`SDIOGetExtDeviceInfo(0xC8)` → `SDIOConnect(3)`, all `0x2001`. Same vendor
handshake as USB. `Sony PTP Extensions` v100, vendor extension id `0x11`.

- **31 operations, 19 vendor.** Includes `0x9207` **SDIOControlDevice** — the
  opcode suspected of being the real power-zoom path that libgphoto2 never
  exposes. It is advertised here, and `0xd2dd` Zoom Operation appears in the
  control array. This is the most promising lead for the kit-lens zoom failure
  of Session 6.
- **15 events, 13 vendor** (`0xc201`–`0xc20d`).
- `GetDeviceInfo` reports **0 properties**, which is normal for Sony: the
  property list arrives from `0x9202` instead. It returns 65 property codes
  plus a second array of 16 control codes (`0xd2c1`, `0xd2c2`, `0xd2c8`,
  `0xd2ca`, `0xd2dd`, `0xd2de`, …).
- `0x9209` SDIOGetAllExtDevicePropInfo returns **80 descriptors** in 1654
  bytes.

Against the USB config tree's 105 vendor codes: 62 in both, 19 advertised only
over the air, 43 present only over USB — including `0xd26a`, the liveview
quality control. The two lists are gathered differently (libgphoto2's tree
versus the camera's own advertisement), so this is a lead to chase, not a
conclusion.

### Images still cannot be transferred

`GetStorageIDs` → **`0x2013` StoreNotAvailable.** The wireless operation list
advertises `GetStorageIDs`, `GetStorageInfo`, `GetObjectHandles`, `GetObject`
and `GetPartialObject`, but storage answers that it is not there — the same
wall transport A hit from a different direction. Liveview remains the only
image data that leaves the camera.

Not yet ruled out: `Still Img. Save Dest.` may have to be set before storage
appears. Over USB `capturetarget` refused every value; over Wi-Fi it is
untested.

### Liveview works, and the limit is the link, not the camera

`GetObjectInfo`/`GetObject` on handle `0xFFFFC002` returns a JPEG at
**1024×680 — pixel-identical to USB.** Handle `0xFFFFC001` returns `0x2009`.

| | USB PC Remote | Wi-Fi Access Point |
|---|---|---|
| liveview resolution | 1024×680 | **1024×680** |
| frame rate | 29.96 fps | **1.31 fps** |
| throughput | 9.24 Mbit/s | 0.39 Mbit/s |
| per frame | 33 ms | median 723 ms, 166–1865 ms |
| frame size | — | 36.2 KiB mean |
| full property tree read | 430–570 ms | **154.7 ms** |

The frame rate is 4% of USB, but **this is not a camera ceiling.** Two pieces
of evidence:

1. The control channel is *faster* over the air than over USB — a full
   property tree read is 155 ms against 430–570 ms. Small payloads fly.
2. The link itself is bad. ICMP to the camera: **79.9 ms average RTT, 182 ms
   peak, 16 ms floor, and 13% packet loss at 1400 bytes.** A 36 KiB frame is
   roughly 26 segments; at that RTT with that loss, 723 ms per frame is fully
   accounted for by the air.

The 2.4 GHz band here carries **20 APs**, and the router's 2.4 GHz radio sits
on channel 1 alongside three hidden APs at 100% signal. On top of that, Access
Point mode routes every frame over **two wireless hops** — PC to router, router
to camera.

So the headline number for AP mode is 1.31 fps, and the honest reading is that
it measures this apartment's 2.4 GHz band, not the ZV-E10. **Wi-Fi Direct
removes the router hop and lets the camera pick its own channel**, which makes
it the next test rather than an afterthought.

### Tools added

    tools/ptpip/client.py      handshake, OpenSession, GetDeviceInfo,
                               Sony vendor handshake, storage probe
    tools/ptpip/wait_pair.py   unattended pairing, survives the dialog wait
    tools/ptpip/probe_init.py  init-packet variant prober

    results/ptpip-identity.json          the stable initiator GUID — do not delete
    results/ptpip-deviceinfo-*.json      decoded DeviceInfo
    results/ptpip-liveview-*.jsonl       per-frame sizes and timings
    results/frames/wifi-liveview-*.jpg   proof frame, 1024x680

## Session 8 — Wi-Fi Direct measured, and the three transports compared

Joined the camera's own access point, `DIRECT-mAZ0:Figaro|ZV-E10`, at
**192.168.122.1** (in Direct mode the camera is the DHCP server and the default
gateway). Association: 2437 MHz, −55 dBm, rx 65.0 Mbit/s MCS 7.

The stored pairing GUID was accepted with **no new approval dialog**, even
though the IP and the network were both different from the Access Point run.
The pairing is bound to the initiator GUID, not to an address.

### The numbers

| | USB PC Remote | Wi-Fi Access Point | Wi-Fi Direct |
|---|---|---|---|
| liveview resolution | 1024×680 | 1024×680 | 1024×680 |
| **liveview fps** | **29.96** | 1.31 | **5.75** |
| throughput | 9.24 Mbit/s | 0.39 Mbit/s | 2.34 Mbit/s |
| frame interval, median | 33 ms | 723 ms | 111 ms |
| frame interval, range | — | 166–1865 ms | 31–796 ms |
| mean frame size | — | 36.2 KiB | 49.7 KiB |
| **full property tree read** | 430–570 ms | 155 ms | **87 ms** (min 45) |
| PTP/IP init | — | — | 5.6 ms |
| Sony vendor handshake | — | — | 598 ms |
| ICMP average RTT | — | 79.9 ms | 80.1 ms |
| ICMP loss at 1400 B | — | **13%** | **0%** |
| storage | unavailable | `0x2013` | `0x2013` |

### Direct beats Access Point by 4.4×, and the reason is not what I assumed

Removing the router hop gives 5.75 fps against 1.31, and throughput rises from
0.39 to 2.34 Mbit/s. But the interesting part is the ICMP row: **average RTT is
identical between the two modes — 80 ms either way — while packet loss goes
from 13% to zero.**

So Access Point mode was not slow because it was *far*; it was slow because
frames were being lost and retransmitted over two congested hops. Direct fixes
the loss. It does not fix the latency, and an 80 ms average RTT against a
**4.4 ms minimum** on a −55 dBm link with no loss at all is not congestion —
that is the camera's own radio duty-cycling. The 31–796 ms spread of frame
intervals says the same thing.

That matters for the earlier conclusion. In Session 7 I attributed the 1.31 fps
to "this apartment's 2.4 GHz band, not the ZV-E10". Half right: congestion
explains the gap between the two wireless modes, but the remaining gap to USB
is the body, and no amount of RF hygiene will close it.

### Control is genuinely better wirelessly than over the cable

A full property tree read takes **87 ms over Wi-Fi Direct against 430–570 ms
over USB** — five to six times faster, with a 45 ms best case. PTP/IP init is
5.6 ms. Small payloads are simply not this camera's problem; bulk transfer is.

This inverts the naive expectation. If the goal is *controlling* the camera,
Wi-Fi Direct is the best transport available, better than USB. If the goal is
*seeing* what the camera sees, USB is 5× better and still only manages 720p-ish
liveview.

### Still no image transfer, on any transport

`GetStorageIDs` → `0x2013` StoreNotAvailable over Direct as well. Three
transports, three refusals. Liveview remains the only image data that leaves
this body under PC Remote.

### Operational notes that cost real time

- **The Direct AP beacons only while the camera sits on its connection screen**,
  and it stops when that screen times out or the body sleeps. Disable
  `Power Save Start Time` before a measurement run.
- **Every session rotates the SSID suffix and the channel.** Observed:
  `mAZ0` on ch 11, `LzE1` on ch 11, `mAZ0` on ch 1, `mAZ0` on ch 6 — same BSSID
  `da:10:68:34:e3:61` throughout. Match on the MAC prefix, never the SSID.
- **`nmcli -t` escapes colons in BSSIDs as `\:`**, so grepping its output for a
  MAC prefix like `10:68:34` silently never matches. This produced a hundred
  consecutive "not beaconing" reports while `iw dev wlo1 scan dump` could see
  the camera the whole time. Detection now reads the kernel scan table.
- **`pkill -f <pattern>` matches the killing shell's own command line.** Two
  shells were killed this way (exit 144). Same trap as the `env/setup.sh`
  watcher in an earlier session.
- This host allows one `managed` interface, so joining the camera costs the
  home network. `tools/wifi_direct.sh` restores it from an EXIT trap.

## Session 9 — the zoom mystery solved, and wireless latency measured

### Sony has two write paths, and libgphoto2 only uses one

`SDIOGetExtDeviceInfo` (0x9202) returns **two** arrays, and the split is the
whole answer to Session 6:

| array | contents | written with |
|---|---|---|
| 0, 65 codes | settable **properties** — ISO, white balance, zoom scale | `SDIOSetExtDevicePropValue` **0x9205** |
| 1, 16 codes | device **controls** — shutter, movie, zoom operation | `SDIOControlDevice` **0x9207** |

`0xd2dd` Zoom Operation is in array **1**. libgphoto2 exposes it as an ordinary
property, so a write goes out as a property set — which the camera accepts with
`0x2001` and then ignores. That is exactly the "accepted but inert" behaviour
recorded in Session 6 against the E PZ 16-50. It was never a camera limitation
and never really a lens limitation: **it was the wrong opcode.**

### Optical zoom works over PTP/IP

`0xd2dd` is `int8`, range **[-1..1]**, and momentary: −1 wide, 0 stop, +1 tele.
Session 6 wrote +1, +2, −1, −2 and +100 over USB — three of those were outside
the legal range. Driven as a control, with the kit lens mounted:

    start        16777216 = 0x1000000
    TELE #1  +48 16777264      WIDE #1  -46 16777270
    TELE #2  +52 16777316      WIDE #2  -54 16777216
    TELE #3   +0 (tele limit)  WIDE #3   +0 (wide limit)

So `0xd25d` Zoom Bar is `0x1000000` plus a **0–100 position**, the same scale
`focalposition` reported over USB. Full travel is about two seconds of motor
time. The motor must be stopped explicitly; a momentary control left asserted
keeps the lens travelling.

### An asserted half-press blocks zoom

The first battery reported no zoom movement at all, contradicting the isolated
test. Cause: it ran an AF half-press (`0xd2c1` = 2) beforehand and the release
had not taken effect. Confirmed as a controlled experiment:

    with half-press HELD   bar 16777216 -> 16777216   delta  +0
    after RELEASE          bar 16777216 -> 16777251   delta +35

The same assertion also suppressed movie recording, which then worked on retry.
**Always release 0xd2c1 before driving anything else**, and treat a silent no-op
as a possible stuck control rather than an unsupported feature.

### Focus mode gates autofocus, and reads lag writes

`0x500a` Focus Mode was `1` = Manual Focus, so the AF half-press did nothing and
`0xd213` never moved. Switched to AF-S (`2`), AF works immediately. Another
instance of the project's recurring lesson: a control that appears inert is
usually gated by another setting.

The property decoder also exposes an **is-enabled** byte that libgphoto2 does
not surface. 15 of 80 properties are currently gated, including `0xd25c` Zoom
Scale (collapsed to `[1000..1000]` because `0xd25f` is on Optical Only) and
`0xd260` Zoom Type Status.

### Latency over Wi-Fi Direct, against USB

| operation | accept | effect | USB accept / effect |
|---|---|---|---|
| full property tree read | **87 ms** (min 45) | — | 430–570 ms |
| property write, White Balance | 574 ms | 1631 ms | ~2 ms |
| property write, Image Size | 211 ms | 1141 ms | ~2 ms |
| focus mode change | — | 1752–1843 ms | — |
| AF half press | **113 ms** | 471 ms | 36 ms / 1024 ms |
| zoom pulse | 122–575 ms | ~2 s full travel | not achievable |
| shutter release | 473 ms | 1269 ms (3 frames, bracket) | 34–66 ms |
| movie start | 264 ms | 3030 ms | 4.0 ms / 3817 ms |
| movie stop | 118 ms | 3236 ms | 9.0 ms / 3077 ms |

**The asymmetry is the story.** Reading is five to six times *faster* than USB;
writing is fifty to two hundred times *slower*. The effect latencies — how long
until the camera actually does the thing — are similar to USB or slightly
better, because those are dominated by the mechanics and not the link.

So wireless is excellent for polling state and poor for rapid command streams.
A remote that reads continuously and writes occasionally will feel better over
Wi-Fi Direct than over USB. Anything needing tight write timing, such as
frame-accurate shutter control, belongs on the cable.

### Camera state

All writes reverted and verified: Focus Mode back to `1` Manual, zoom returned
to `16777216` fully wide, Image Size `16`, White Balance `2`. The single
"MISMATCH" reported during the first battery's restore was a settle-window
artifact — the value was correct once polled rather than checked after a fixed
sleep, the same trap as `0xd254` over USB.

### Tools added

    tools/ptpip/props.py         decodes SDIOGetAllExtDevicePropInfo, including
                                 the is-enabled byte libgphoto2 hides
    tools/ptpip/control.py       the 0x9205 / 0x9207 split, with a zoom helper
                                 that always stops the motor
    tools/ptpip/bench_direct.py  the latency battery above
    tools/wifi_hold.sh           join the camera's AP and stay, then restore

Note on the decoder: the dataset has an **8-byte header**, two uint32s, not
one. Starting at offset 4 makes the first property code read as `0x0000` and
the whole walk aborts silently on descriptor one.

## Session 10 — latency of the controls that matter while recording

Measured in **Movie M** (`0x500e` = 32851) over Wi-Fi Direct, comparing an idle
camera against one that is actually rolling. Property codes, identified from
live values rather than guessed:

| code | control | encoding |
|---|---|---|
| `0xd226` | ISO | uint32, `16777215` = AUTO, 32 choices |
| `0xd229` | Shutter speed | uint32, numerator≪16 \| denominator (`0x1007D` = 1/125) |
| `0x5007` | Aperture | uint16, ×100 (`350` = f/3.5) |
| `0xd2dd` | Zoom | int8 control, −1/0/+1 |

### The numbers

| control | idle accept | idle settle | **recording accept** | **recording settle** |
|---|---|---|---|---|
| Shutter speed | 169 ms | 254 ms | **185 ms** | 700 ms |
| Zoom (start moving) | 404 ms | — | **236 ms** | — |
| ISO | 430 ms | 2123 ms | **1173 ms** | 864 ms |
| Aperture | — | — | **refused** | — |
| movie start | 451 ms | 405 ms to state change | | |
| movie stop | 285 ms | 646 ms | | |

### What this means for a wireless remote

**Shutter speed is the only genuinely responsive control** — about 185 ms to
acknowledge and well under a second to take effect, and recording barely
changes it.

**Zoom works while rolling**, and is actually *faster* to start during
recording (236 ms) than idle (404 ms). Position moved 45 → 53 on the 0–100
scale during a one-second pulse, so roughly 8 units/second of travel under
remote control — slow and smooth, which is usable for a deliberate push but
useless for a snap zoom.

**ISO is the problem.** Recording nearly triples the time the camera takes just
to *acknowledge* the write, from 430 ms to 1173 ms. Curiously the settle time
drops (2123 → 864 ms), so the total is similar — the camera simply blocks the
acknowledgement for longer while it is busy. Either way, changing ISO mid-take
over Wi-Fi is a one-to-two second commitment.

**Aperture cannot be set at all over PTP/IP.** `0x5007` reports `getset = 0`
with a dummy `[0..65535]` range, in stills M and in Movie M, idle and
recording alike. This **contradicts transport A**, where libgphoto2 exposed
`f-number` with a real choice list of f/3.5…f/22 and Session 6 successfully
wrote it. So aperture is settable over USB and refused over Wi-Fi on the same
body with the same lens. Worth one more check in Aperture-priority mode before
calling it final, but as measured, it is a wireless-only restriction.

### Zoom bar encoding is mode dependent

`0xd25d` carries a mode flag in its high byte: `0x1000000` in stills,
`0x2000000` in Movie. During recording an additional `0x010000` bit appeared
(`0x2010035`), most likely a "zoom in progress" flag. Only the low byte is the
0–100 position, so mask before comparing across modes — a raw delta across a
mode change reads as tens of thousands.

### A caution about the movie control

`0xd2c8` is a **button press, not a state**. Writing 2 then 1 toggles. The stop
step in this run read `0xd21d` as already 0, so its press started a *second*
recording rather than stopping the first. That was caught and stopped, and the
camera finished idle, but there may be a stray short clip on the card. Always
read `0xd21d` immediately before toggling, and verify after, rather than
assuming the press did what was intended.

### Camera state

Everything restored and verified by readback: ExpProgram 1 (M), ISO 2000,
shutter 1/125, aperture f/3.5, zoom bar 16777216 (fully wide), Movie Rec State
0, Image Size 16, White Balance 2, Focus Mode 1 (Manual).

## Session 11 — aperture is controllable after all, and how to queue steps

### Aperture: a relative control wearing a property's clothes

`0x5007` reports `getset = 0` with a dummy `[0..65535]` range, so Sessions 10
recorded it as "cannot be set at all over PTP/IP". **That was wrong**, and the
mistake was never attempting the write — only reading the flag.

| attempt | result |
|---|---|
| `0x9205` property set to 400 | `0x2001`, value unchanged |
| **`0x9207` SDIOControlDevice** | `0x2001`, **560 → 450** |

The value is a **signed step, not a target**: `1` stops down one notch, `65535`
(−1) opens up one notch. Large magnitudes run to the end stop, which is why an
early probe writing 800 jumped straight to f/32.

So the ZV-E10 has **two relative controls** on the same opcode — `0xd2dd`
Zoom Operation and `0x5007` Aperture — both of which look inert or read-only
through libgphoto2's property view. The lesson from Session 9 generalises:
**on this body, `getset = 0` means "not a property", not "not settable".**

### Relative controls want pacing, not acknowledgement

Confirming each step by polling made three presses land anywhere between one
and five notches. The cause is the same read lag as everywhere else: a refresh
straight after a write returns the old value, so the code both mis-detected
limits and, by polling flat out, starved the next write.

Measured, sending five steps and counting the notches on the way back:

| gap between steps | notches delivered |
|---|---|
| 0.8 s | **5 of 5** |
| 1.2 s | **5 of 5** |
| 1.8 s | **5 of 5** |

The body wants a gap, not an acknowledgement. `_relsync` now sends a step every
0.9 s and reads once at the end. Three presses give exactly three notches in
both directions, verified f/4.5 → f/8 → f/4.5.

### Queueing rapid presses: predict, do not re-derive

Fast repeated d-pad presses only moved one notch because each press computed
"one step from whatever the camera last reported" — and with an ISO write
taking up to 1.2 s to acknowledge, presses two and three saw the same stale
value and recomputed the same target.

The fix is to accumulate intent locally rather than dropping it:

- **Enumerated properties** (ISO, shutter) keep a `targets[name]` — the
  predicted value. Each press advances it immediately, the display switches to
  it at once, and the worker writes toward the newest target. Coalescing is
  then safe because the target already contains every press. `_refresh` will
  not overwrite a value that has a pending target, or the display would snap
  back to the lagging one.
- **Relative controls** (aperture) cannot be predicted, because how far one
  notch moves depends on the lens and its focal length. They keep a net
  `steps[name]` count instead, which the worker walks off at the paced rate.

Verified: three presses, 50 ms apart, `1/45 → 1/30 → 1/20 → 1/15`.

### Aperture range is coupled to zoom

The kit lens's maximum aperture moves with focal length, and PTP reflects it:
part-way through the zoom range the open end of the scale was f/4.5, not the
f/3.5 the lens reaches at its wide end. A saved aperture therefore may not be
reachable until the lens is back where it was — the same class of problem as
the lens-derived `f-number` choice list in Session 6.

### Controller wiring

The adapter presents **two identical event devices, one per socket**, and the
pad was on `event11` while `event12` was empty. Picking the first match read
the empty port: the UI rendered correctly and no input ever arrived. The app
now listens on every matching node.

Its right stick also reports **`ABS_RZ` as the horizontal axis and `ABS_Z` as
the vertical one**, the opposite of the usual convention.

### Camera state

`ExpProgram = 1` (M), ISO 2000, shutter 1/125, zoom fully wide, Movie Rec 0,
Image Size 16, White Balance 2, Focus Mode 1 (Manual). Aperture is **f/4.5**:
stepping it fully open over PTP stops there rather than at f/3.5, even with the
lens returned to the wide end, so the last third of a stop has to be set on the
body.

## Session 12 — one probe for every PC connection

`tools/probe_connections.py` walks all six ways this body can be attached to a
PC and reports which is active, which is merely available, and why each of the
others is not. It is read-only: it opens sessions, reads properties and pulls at
most one liveview frame, and never writes a property, trips the shutter or
touches storage.

Run with `--skip-wifi` for a fast USB-only pass; the full run takes about a
minute because it sweeps the LAN for port 15740 and waits out a Wi-Fi rescan.

### What it checks, and what it does with the answer

| layer | how | what a failure tells you |
|---|---|---|
| USB bus | sysfs walk for vendor `054c`, reading each interface's `bInterfaceClass` | class `06` = PTP, `08` = Mass Storage, `0e` = UVC. The class **is** the menu setting, so this distinguishes "wrong mode" from "broken cable" |
| interference | `pgrep gvfsd-gphoto2` | that daemon claims the PTP interface and makes a working camera look dead |
| PC Remote | libgphoto2 autodetect, `init`, abilities, one config read, one liveview frame, storage | |
| Mass Storage / MTP | mounted removable volumes, gvfs camera mounts | ignores SMB and other network mounts |
| USB Streaming | `/dev/video*` whose sysfs ancestor carries the Sony vendor id, then `v4l2-ctl --list-formats-ext` | the machine's own webcam is explicitly labelled "not the camera" |
| Wi-Fi AP | threaded sweep of the local /24 for port 15740, then the full PTP/IP and Sony vendor handshake | |
| Wi-Fi Direct | kernel scan table matched on the MAC prefix, or the current association | |

Diagnosis rather than just a verdict: an unpaired GUID points at
`tools/ptpip/wait_pair.py`, a refused session explains that a client killed
without `CloseSession` blocks new ones, and a missing Direct beacon explains
that the AP stops when the connection screen times out.

### Baseline, USB PC Remote, firmware 2.01

    USB          054c:0d97, one interface, class 06 subclass 01
    libgphoto2   'Sony ZV-E10 (Control)'
    init         239 ms
    abilities    capture image, liveview, trigger capture, config
    config tree  150 nodes in 909 ms
    liveview     121731 bytes in 34 ms
    storage      [-1] Unspecified error   <- expected, see Sessions 7 and 8

Two numbers worth keeping. The tree is **150 nodes**, against 141 with the
prime and 143 with the kit lens in Sessions 4 and 6 — the surface grows as the
body unlocks features, so a node count is only meaningful next to the lens and
mode it was taken in. And a **121 KB liveview frame in 34 ms** over USB against
36–50 KB at 111–723 ms over Wi-Fi: the cable carries roughly three times the
frame at a twentieth of the latency.

Only the class-06 interface is present, so USB Streaming and Mass Storage are
correctly reported unavailable rather than broken. Both forms of Wi-Fi are
likewise absent, which is expected: the USB and Wi-Fi forms of PC Remote are
mutually exclusive, as are PC Remote and USB Streaming.

## Session 13 — the controller now speaks both transports

`tools/gamepad/camera_remote.py` used to be hard-wired to PTP/IP at
192.168.122.1, so with the camera on USB it could not connect at all. It now
detects the transport at startup the way `probe_connections.py` does -- USB
first, because USB does not depend on a menu screen staying open -- and adapts
to what that transport can actually do.

### The two transports are not interchangeable

`tools/gamepad/backends.py` holds one class per transport behind a common
interface, because the same four controls are reached quite differently:

| control | USB PC Remote (libgphoto2) | Wi-Fi Direct (our PTP/IP) |
|---|---|---|
| ISO | `iso` radio, absolute | `0xd226`, absolute |
| shutter | `shutterspeed` radio, absolute | `0xd229`, absolute |
| **aperture** | `f-number` radio, **absolute**, 12 choices from f/3.5 | `0x5007`, **relative steps** |
| **zoom** | **unavailable** | `0xd2dd` momentary motor |
| record | `/main/actions/movie` toggle | `0xd2c8` button press |

Aperture and zoom are mirror images of each other, and both mismatches come
from the same root cause. libgphoto2 exposes `0xd2dd` as a *property*, and this
body only honours it as a *control*, so zoom is inert over USB — the Session 6
dead end. Over PTP/IP the reverse happens to aperture: `0x5007` reports
`getset = 0`, ignores property writes, and only moves as a relative step.

So each backend declares, per parameter, whether it is writable and whether it
is absolute or relative, and the controller adapts. Where a control genuinely
cannot work it says why rather than failing silently: pushing the stick on USB
prints *"zoom needs Wi-Fi: libgphoto2 cannot send the control"*.

Verified over USB: three fast shutter presses `1/90 -> 1/250`, three aperture
presses `f/4.5 -> f/8`, both stepped back exactly, clean shutdown.

### Aperture reaches further over the cable

> **Wrong, corrected in Session 14.** The f/4.5 floor was not a property
> of the relative control. The kit lens's maximum aperture varies with
> focal length, and the lens was sitting at 24 mm rather than at its
> wide end. Stepping `0x5007` reaches f/3.5 at 16 mm.

Stepping `0x5007` fully open over Wi-Fi stopped at **f/4.5** even with the lens
returned to its wide end, and no number of further steps moved it. Over USB the
`f-number` list contains **f/3.5** and setting it works immediately. The
relative control therefore has a floor the absolute list does not — worth
remembering before concluding a value is unreachable because one transport
refused it.

### Camera state

Restored to the project's golden settings and verified: ISO 2000, shutter
1/250, f/3.5, M, Manual focus, RAW, Continuous Bracket 2.0 EV 3 Img.

Two quirks recurred during the restore, both already catalogued. `f-number`
killed its child process with exit 139 when set in the middle of a batch, and
succeeded immediately when set alone in a fresh session a few seconds later —
the session-churn segfault from Session 5. And `d254` reported
`mismatch now='20971760'` against a wanted value of `20971760`, the benign
settle-window artifact.

## Session 14 — zoom over USB: it was the library, not the cable

Session 13 shipped a controller that told the owner *"zoom needs Wi-Fi"*. He
said that was false. He was right, and the claim had been wrong since
Session 6: every "zoom does not work over USB" result in this project was
really "libgphoto2 cannot send the opcode that moves it".

### What was actually tested, and what it showed

| over USB via libgphoto2 | result |
|---|---|
| `d25c` Zoom Scale, RAW | read-only — zoom is gated by File Format |
| `d25c` Zoom Scale, **JPEG** | **writable**, range 1000–2000 step 100 |
| `d25c` set to 1500, and stepped +100 at a time | accepted, **inert** with the kit lens |
| `d2dd` as its TEXT widget, blind | accepted, **inert** |

So the surface unlocks correctly on USB — switching File Format to JPEG makes
`d25c` writable and flips `d25f` to Clear Image Zoom — but nothing libgphoto2
can write actually moves the lens, because it writes properties and these are
controls.

### Raw PTP on the bulk endpoints

`tools/usbptp/usbptp.py` speaks PTP straight to the USB bulk endpoints with
pyusb: interface 0, class 6, bulk in `0x81`, bulk out `0x02`, no kernel driver
attached. The container is four fields — length, type, code, transaction id —
and the Sony handshake is byte for byte the one we already send over Wi-Fi.

With that, `SDIOControlDevice` is reachable on the cable, and zoom works:

    position 0 -> 16 -> 51 -> 16 -> 0

**Zoom was never a USB limitation.** PTP is the same protocol on both
transports; only the framing differs. Anything the Wi-Fi client can do, the
cable can do.

### Both transports now have identical capabilities

`tools/gamepad/backends.py` was rebuilt around a single `SonyPtp` class holding
every opcode, property code and semantic. A subclass supplies only three hooks
— read properties, set a property, send a control — so USB and Wi-Fi cannot
drift apart. Verified over USB through the controller: zoom 0 → 29 → 0, three
fast shutter presses `1/90 → 1/30` and back, three aperture steps
`f/3.5 → f/5.6` and back.

The cost is that aperture is now relative on USB too, where libgphoto2 had
offered an absolute `f-number` list. That is the honest trade: one code path,
one set of semantics, zoom everywhere. `tools/probe_connections.py` still uses
libgphoto2, which remains the better tool for surveying the config tree.

Only one client may hold the USB interface, so a gphoto2 session must be closed
before the controller connects, and vice versa.

### Aperture tracks zoom, live

Zooming with the controller moved aperture from f/3.5 to f/4 on its own: the
kit lens's maximum aperture varies with focal length and the body reports it
immediately. This also explains Session 13's f/4.5 floor — the lens was at
24 mm, not at its wide end.

### Two familiar traps recurred

The **first property write after connecting is silently discarded**, and raw
PTP over USB is no exception: a lone `ISO -> 2000` vanished, and the same write
landed after burning a no-op first. And a `set_value("Standard")` on
`imagequality`, whose choices are `RAW`, `RAW+JPEG`, `JPEG`, was silently
ignored rather than refused — libgphoto2's silent no-op on an out-of-list
value, exactly as recorded in Session 4.

### Camera state

`restore_golden.py --check`: **camera matches the owner's settings** — ISO 2000,
1/250, f/3.5, M, Manual focus, RAW, Continuous Bracket 2.0 EV 3 Img.

## Session 15 — documentation audit, and the pairing survives a power cycle

The owner asked whether every finding had actually reached these files. It had
not, in four ways, all now fixed: the ten opening questions were still listed as
open when seven were answered; three superseded conclusions (Session 4's "zoom
is inert", Session 6's "every zoom control path fails", Session 13's "aperture
reaches further over the cable") carried no forward pointer, so a top-down
reader carried a wrong belief for hundreds of lines; eleven tools were in the
tree with no mention anywhere; and no figure cited the `results/` file it came
from. The README's layout block was also malformed — a bullet had been pasted
into the middle of it.

The substance was mostly present. Two things worth noting about what an audit
like this does and does not catch: a grep for `RTL8852` found nothing although
the one-`managed`-interface limit **is** recorded, phrased without the chipset
name; and a filename-based check flagged 28 `results/` files as unmentioned when
almost all of their findings were written up in prose. Absence of a string is
weak evidence of absence of a finding.

### The pairing survives the camera's Wi-Fi being cycled

Direct was re-enabled by the owner after having been off, and reconnecting took
**no new approval**: the stored GUID in `results/ptpip-identity.json` was
accepted straight away, with the SSID suffix and channel having rotated again in
the meantime (`DIRECT-mAZ0:Figaro|ZV-E10`, now on channel 6, same BSSID). So the
pairing is stored against the GUID and outlives both the radio being turned off
and the SSID rotation. Only the identity file matters; losing it costs an
approval, nothing else does.

Reachability confirmed end to end: camera at `192.168.122.1`, port 15740 open
after ~6 s (it is not open the instant the association completes — the retry
loop is necessary), `OpenSession` 256.6 ms, `GetDeviceInfo` 140.8 ms, firmware
still 2.01, 31 operations of which 19 are vendor, and `0x9207`
`SDIOControlDevice` present as expected.

One new datum for the duty-cycling story from Session 8: 8 pings, **0% loss**,
min **3.87 ms**, avg 67.3 ms, max 309 ms. The minimum is lower than any figure
recorded so far, which strengthens the reading that the ~80 ms average is the
camera's radio sleeping between beacons rather than a slow link — a link that
can answer in 3.9 ms is not a slow link.

---

# Appendix — where each number's raw data lives

Every figure above came from a file in `results/`. The prose was written up per
session but the filenames were never cited, which made a number hard to trace
back to the run that produced it. This table closes that gap. Timestamps are
omitted; match on the stem.

| Result file stem | Produced by | Backs |
|---|---|---|
| `probe-usb` | `tools/probe-usb.sh` | Session 1, first contact |
| `liveview` | `tools/bench/ptp_bench.py` | Session 1, liveview 26.0 fps / 8.53 Mbit/s |
| `INVALID-cache-not-wire-propread` | `tools/bench/ptp_bench.py` | nothing — kept deliberately. It timed libgphoto2's cache, not the wire. The `INVALID-` prefix is the convention for a run whose method was wrong |
| `rawptp` | `tools/bench/raw_ptp.py` | Session 1, the vendor-handshake stall that Session 14 finally resolved |
| `settings` | `tools/bench/settings_bench.py` | Session 2, property write latency (n=25 each) |
| `shootmode` | `tools/bench/shootmode_bench.py` | Sessions 3 and 5, Photo / Video / S&Q switching |
| `settle` (+ `.originals.json`) | `tools/bench/settle_bench.py` | Session 4, acceptance versus effect — the ~100× gap |
| `sweep` (+ `.originals.json`) | `tools/bench/sweep.py` | Session 4, every writable node; the first-write-discarded quirk |
| `conditional` | `tools/bench/conditional.py` | Session 4, which nodes unlock which others |
| `capture-still`, `capture-burst`, `capture-bracket`, `capture-trigger`, `capture-movie`, `capture-af`, `capture-download` | `tools/bench/capture_bench.py` | Session 4, shutter / sustained rate / movie 4 ms-to-command-3.8 s-to-obey / AF / the `0x2013` transfer refusal |
| `liveview-quality` | `tools/bench/liveview_quality.py` | Session 4, the quality table (1024×680 @ 29.96 fps) |
| `zoom` | `tools/bench/zoom_probe.py` | Sessions 4–5, zoom on the prime |
| `baseline-kitlens`, `zoom-optical-as-is` | `tools/bench/zoom_optical.py` | Session 6, every zoom path failing under libgphoto2 |
| `inventory` | `tools/inventory.py` | Sessions 4 and 6, the 141-node tree |
| `ptpip-identity.json` | `tools/ptpip/client.py` | not a measurement — **the pairing GUID.** Deleting it costs a pairing approval on the body |
| `ptpip-deviceinfo`, `ptpip-props-direct` | `tools/ptpip/client.py`, `props.py` | Sessions 7–8, the wireless property surface |
| `ptpip-liveview` | `tools/ptpip/measure.py` | Sessions 7–8, wireless liveview fps and throughput |
| `ptpip-measure-wifi-direct` | `tools/ptpip/measure.py` | Session 8, the three-transport comparison |
| `ptpip-zoom-direct` | `tools/ptpip/control.py` | Session 9, optical zoom over the air |
| `ptpip-bench-direct` | `tools/ptpip/bench_direct.py` | Session 9, latency A versus C |
| `ptpip-recording-latency` | `tools/ptpip/bench_direct.py` | Session 10, the controls that matter while recording |
| `frames/` | several | sample liveview JPEGs, kept for the resolution claims |

Two things are deliberately absent from `results/`:

- **Session 14's zoom-over-USB verification** was run interactively through
  `tools/usbptp/usbptp.py` and the gamepad, and the positions
  (`0 → 16 → 51 → 16 → 0`) were read off the terminal rather than logged. It is
  reproducible in one command but there is no file to point at, which is a
  weaker standard of evidence than the rest of this document holds itself to.
- **Transport B has no files at all**, because it has never been measured.
