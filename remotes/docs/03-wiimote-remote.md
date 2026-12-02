# The Wii Remote remote: `wiimote_remote.py`

A Wii Remote (optionally with a Motion Plus and a Nunchuk) drives the SCORP Mini 3 Pro and the ZV-E10, and a window shows the camera's
liveview and the state of every control.

    python3 wiimote_remote.py                 # live: gimbal over Bluetooth, camera over Wi-Fi Direct
    python3 wiimote_remote.py --preview       # PREVIEW: reads the remote, drives a SIMULATED gimbal, connects to nothing
    python3 tools/wiimote_check.py --calibrate   # once per remote (or the "Calibrate remote" button in the window)

## Controls

| Control | Device | Does |
|---|---|---|
| **B** (hold) | gimbal | **follow**: the gimbal points where the remote points (yaw + pitch). `--b-toggle` makes B a toggle |
| **Home** | gimbal | **sync**: the remote's current direction becomes the gimbal's current direction. The first B press syncs by itself if you never pressed Home |
| **1 / 2** held 3 s | gimbal | store the gimbal's current yaw/pitch in slot 1 / 2 (the remote buzzes; `--hold` changes the time) |
| **1 / 2** pressed | gimbal | go to slot 1 / 2. An empty slot does nothing. B cancels a go-to |
| **1 + 2** held 2 s | gimbal | **home**: roll back to 0 first (the roll recentre; lands within a few degrees), then yaw 0 / pitch 0. Holding both cancels what 1 or 2 would do alone; B cancels it |
| **Nunchuk stick** | gimbal | move the gimbal: slow at a light push, fast at full push (Settings → Nunchuk stick speed). Cancels a go-to. While B follows, it shifts where the remote points instead |
| Nunchuk C / Z | camera | next / previous menu page: Exposure (ISO, shutter, aperture, EV), Color (white balance, picture profile, DRO), Focus & drive (focus mode, metering, drive), Movie (resolution, frame rate, bitrate), Mode (shoot mode, zoom mode) |
| D-pad up / down | camera | zoom tele / wide while held |
| D-pad left / right | camera | select a camera setting: walks through all four menu pages in order |
| + / − | camera | step the selected setting. Aperture: − = higher f-number (smaller opening), + = lower |
| **A** | camera | Movie or S&Q mode: start / stop recording. Any stills mode: take a picture |

Hold the remote like a TV remote: it points with its IR end. The window's close button (or Ctrl-C) quits and runs the same
shutdown as the other remotes (gimbal stop sequence, speed restored, gimbal left in LOCK mode; zoom stopped, camera
closed).

## How following works

- **Global or local** (Settings tab, FOLLOW; saved). **Global** (the default): once synced (Home, or the first B), the
  remote's direction *is* the gimbal's until you re-sync; yaw drift shows up as a slowly growing mismatch. **Local**:
  every B press re-syncs, so the gimbal turns by as much as the remote turns *from where it was when B went down*, like
  lifting and moving a mouse. Nothing absolute is kept between presses, so yaw drift can only build up while B is held
  (and the gyro zero is frozen then anyway). Pitch is relative in local mode too: the remote held level keeps the
  gimbal's pitch where it was. The ghost marker (where the remote would send the gimbal) is only drawn in global mode.
- **The Nunchuk stick** (dead zone 15 %) drives the gimbal open loop through `GimbalController.drive()`, like walking
  and running in a game: past the dead zone it moves at the **low** speed, and the speed climbs with the square of the
  push to the **high** speed at full push (two handles on one slider in Settings, 2.3-22°/s, default 3 / 15; half-way
  is a quarter of the way up the range). Speeds are converted to joystick units with the same
  measured deg/s per unit as the follow loop, never below the smallest command that moves. It works in any mode except
  while following, where it moves the synced frame instead (the offset between remote and gimbal changes at the stick's
  speed, and the follow loop carries the gimbal along). In **global** mode that means a stick move made *without* B is
  undone at the next B press (the remote still points where it pointed); in **local** mode it stays. The stick's
  centre is its reading when the Nunchuk is plugged in (if within 25 of 0; this one rested at +4 / 0), and its full
  travel is taken as 85 until a bigger deflection is seen.
- **With a Motion Plus**, the remote's orientation comes from a Mahony filter: the gyro is integrated and pitch/roll are
  pulled towards gravity. Yaw has no absolute reference, so it drifts slowly (a few degrees a minute is normal); press Home
  to re-sync. The gyro zero is re-measured whenever the remote lies still for 1.5 s.
- **Slow yaw pans were being erased (fixed 2026-09-30).** The gyro-zero tracker judged "lying still" by the samples'
  spread around their own mean, so any steady turn counted as still and was absorbed as drift after 1.5 s (a replay
  lost 3/4 of every constant-rate turn, 0.5-15°/s). Now the zero is never touched while following (B held), needs a
  dead-still accelerometer too, and after the first estimate of a connection only accepts drift within 0.4°/s of
  the current zero. Replayed: 0.5°/s for 20 s reads 10.4° of 10°, 2°/s reads 43° of 40°.
- **Without a Motion Plus**, gravity gives pitch and roll but not heading. B then follows pitch, and **tilting the remote
  sideways turns the gimbal** (8° dead zone, full speed at 40°), like a steering wheel.
- Roll is never followed: the gimbal keeps the horizon. (Roll and yaw share one field of the joystick frame, and roll has a
  dead band and ±25° of travel; see 01-gimbal-remote.md.)
- The gimbal is driven by `GimbalController.aim()`: **one global speed curve and one setting.**

  **The gimbal, measured** (2026-09-30, stored joystick speed 45, each command held 1-1.5 s with a frame every
  30 ms and zeros after, as the app sends them):

  | | yaw | pitch |
  |---|---|---|
  | smallest command that moves | ~25 (20 does not) | ~20 |
  | slowest possible speed | ~2.3°/s | ~2.3°/s |
  | speed per command unit | 0.082°/s, linear to full | 0.105°/s, linear to full |
  | full speed | ~22°/s | ~26°/s |
  | start delay | 0.3-0.5 s | 0.3-0.7 s |
  | coast after zeros | ~0.4 s worth of its speed | ~0.45 s worth |

  **The curve:** speed = min(top speed, 0.8 x angle), at least 2.3°/s, plus the remote's own (smoothed) speed. 0.8/s
  = 1 / (e x 0.45 s) is the highest gain that never overshoots a delay that long, so the one setting, **top speed**
  (3-22°/s, default 15), only caps big moves and cannot cause oscillation. Each axis **stops inside 1°** (the slowest
  move coasts ~1°, so it lands on the target) and **restarts only beyond 2°**: the hysteresis keeps whole-degree pitch
  readings and the remote's drifting yaw from making it hunt. Sub-degree precision would be meaningless anyway: the
  remote's yaw has no absolute reference. Pans slower than ~2.3°/s cannot be matched smoothly; the gimbal steps along.
  The Settings tab draws the curve, the stop/restart bands, and the speeds measured this session.

  **Simulated** on the measured gimbal: a 40°/25° move settles in 3.6 s with <= 0.7° overshoot and no direction
  reversals; a 3° correction in 1.2 s; a steady 5°/s pan trails by 0.4°; 1°/s pans step with < 2.3° error. With the
  gimbal 50% faster, 30% slower, a 0.5 s delay or a stiffer dead band it still never hunts (at worst it stops 1-2° off,
  inside the restart band); only faster *and* more delayed together gave one reversal.

  **How it got here** (all 2026-09-30): a plain proportional loop (22 units/deg, stored speed accidentally 99)
  oscillated on pitch; a bench measurement that stopped *sending* after each pulse (the gimbal keeps its last command
  until it times out) made the gimbal look like it coasted 1.6 s, and a predictive loop built on that chattered at
  targets; a refit on live data and then the clean measurement above gave the real, much simpler gimbal. The
  equaliser, dead / damping zone sliders, response and prediction settings that were tried along the way are gone.
- The follow target is smoothed over `--smooth` 0.12 s so a shaking hand does not shake the camera.
- Go-to uses the same loop, finishes when both axes have sat in their dead zones for 0.5 s, and gives up after 20 s. Slots live for the session only:
  the gimbal's yaw zero is not stable across power cycles.

## The window

Left: the liveview (Wi-Fi Direct measured ~5.75 fps in zve10-camera; the fps is shown), a REC badge, the shoot mode
(MOVIE/PHOTO + program), the three settings with the selected one highlighted, and the zoom position.
Right: the remote (buttons lit while held, battery, whether it follows yaw, calibration state, an attitude indicator),
the gimbal (mode IDLE/FOLLOW/GOTO, an aim view of yaw across and pitch up with the gimbal, its target and the slots, pose,
commands, slot contents and a progress bar while 1/2 is held), the camera, and the last events.

## Movie settings, scopes and the exposure meter (2026-09-30)

- **Movie page**: Resolution is the file format (`0xd241`: 8 = 4K, 9 = HD); Frame rate and Bitrate are two views of
  one camera code, the recording setting (`0xd242`, Sony SDK CrRecordingSettingMovie: 0x1c = 120p 100M, ...). A
  frame-rate change keeps the bitrate when that pair exists, else takes the highest for the new rate; the bitrate
  choices are those of the current rate. Checked on the body: HD offers 1/24/2/26/3/28/30 = 60p 50/25, 30p 50/16,
  24p 50, 120p 100/60 (its menu exactly), 4K 32/35/34/37 = 30p 100/60, 24p 100/60; a format change shows after
  2-2.6 s and the camera picks a matching quality itself. 120p → 60p (landed on 50M) and 50 → 25M were written and
  restored. Creative Style was removed from the menus.
- **Scopes** (top right of the feed, the Scopes button shows / hides them, saved): an exposure histogram (luma bars
  with R, G, B lines, clipping warnings over 0.5 %) and a colour spectrogram (x = the last 120 frames, y = hue,
  brightness = how much of that hue, weighted by saturation). Computed here from every liveview frame
  (`common/frame_stats.py`, frame decoded at 96 px wide, ~10 ms in plain Python); the feed still ran 6.5-7.4 fps.
- **Exposure meter** (top of the Status tab): -3..+3 EV in 1/3 steps like the camera's metered-manual scale, from
  the preview's mean linear luminance against middle grey (0.18), i.e. average metering of what the liveview shows.
  It follows the settings only while the camera's Live View Setting Effect is on (that switch is not offered over
  Wi-Fi).

## Viewing LUT (2026-09-30)

The dropdown at the top right of the feed ("LUT off") shows a flat picture profile as a normal Rec.709 picture, on
this screen only: the camera records exactly what it would without it. Choices: **off**, **auto** (follows the
camera's picture profile: PP5 Cine1, PP6 Cine2, PP7 S-Log2, PP8 S-Log3 / S-Gamut3.Cine, PP9 S-Log3 / S-Gamut3,
PP10 HLG2; PP1-PP4 and PP off need none), or one gamma by hand (S-Log3, S-Log2, HLG / HLG1-3, Cine1-4), which is
what to pick if a profile's gamma was changed in the camera, since PTP only reports the profile number. The chip
next to it says what is applied. Saved with the other settings.

`common/lut.py`: each gamma is decoded to scene reflectance with Sony's published formulas (S-Log3, S-Log2, the HLG
OETF; Cine1-4 as power laws through their published grey / range / clip points), then encoded as Rec.709 with a soft
shoulder above 0.6. Checked: 18 % grey lands at 105/255 (41 %) and 90 % white at 230 for every gamma, and every
table is monotonic. It is one curve for R, G and B (`bytes.translate`) plus a saturation boost for the wide gamuts
(1.2-1.4, GdkPixbuf in C); there is no gamut matrix, so hues are close, not exact: good for framing and exposure,
not for judging colour. Cost: ~5 ms decode + ~4 ms grade for a 1024 x 680 frame. With a LUT on, the exposure meter
decodes through the same curve, so a correctly exposed S-Log3 picture reads 0 EV instead of about -1; the histogram
and spectrogram still show the camera's own signal.

## Gimbal mode (2026-09-30)

The app used to run the gimbal in mode 4 (LOCK_PLUS_R), the only mode in which roll can be driven, and set LOCK only
on exit, so while it ran the gimbal was never in plain Lock. Settings → GIMBAL MODE now picks the mode while running:
**Lock (0, the default)**, Lock + roll (4), Pan follow (1), Pan + tilt follow (2), 3-axis follow (3). It is set when the
app starts (`gc.GimbalController.start()`, from `cfg.run_mode`) and whenever it is changed, without blocking
(`request_mode()` / `service_mode()`: resent every 0.8 s, up to 4 times, until the telemetry shows it). The panel shows
the mode the gimbal reports, and notices when it was changed on the gimbal itself. Exit still leaves Lock.
Home (1 + 2) still levels the roll in any mode: it switches to mode 4 for that step and back afterwards (also when
B cancels it). Tested against the simulated gimbal and a fake live link (resend and give-up); not yet on the gimbal.

## Recording (2026-09-30)

A live run reported "recording STARTED" four times and never STOPPED. Traced on the body with a test clip: a start
took 2-7 s to show in `0xd21d` (0 idle, 1 recording) and a stop 3.8 s, and a press made while the camera is still
starting or stopping is ignored by it. The worker only waited 6 s, and A presses made meanwhile were queued and
replayed afterwards, so the recording could toggle more often than pressed. Now the state is read right before the
press, the wait is 10 s, A is dropped (with a message) while a start / stop is in flight, the REC badge shows
"starting …" / "stopping …", and every change of `0xd21d` goes to the events and the log (`kind: rec`), including a
stop the camera makes by itself (a card too slow for 100M, for example).

**Clips that ended after 2-3 s (fixed 2026-09-30).** The next run showed every recording started with A stopping by
itself 2.5-3 s later (9 of 9), while one started on the camera ran 28 s. Tested on the body (`0xd21d` polled every
0.2 s): the app sent the movie button as "down" (2) then "up" (1) 0.25 s later, and the ZV-E10 takes that up as a
stop. Down alone kept a recording going for 6 s until an up stopped it; a second down stops it too; an up while idle
does nothing. `backends.toggle_record()` now sends only down, for start and stop: three start/stop cycles in a row
held each recording until the next press (start 0.5-0.9 s, stop 2.3-2.7 s). A recording also keeps going if the
app quits or loses the camera. This is in the shared backend, so the PS2 remotes get the fix too.

## The Camera tab

Every setting above as a menu (− / list / +), grouped in the same pages; the one the remote has selected is
highlighted, and settings the camera will not take right now are greyed out (EV in M; aperture only steps, so it has
no list). Choice lists come from the camera itself, so only what the current mode allows is offered. Also: **feed
rotation** (0°, 90° ↻, 180°, 90° ↺; saved) for a camera mounted vertically, which turns only the picture on screen;
live view on / off; Record / Photo and hold-to-zoom buttons.

Names: libgphoto2's names for the same values over USB (zve10-camera inventory), matched by position; Sony's SDK names
for Creative Style (1-6, 13 = Sepia); docs/04 for Zoom mode. Checked on the body 2026-09-30: all read back as the
camera's screen shows them, and white balance (Auto → Daylight, 190 ms) and DRO (Auto → Lv1, 658 ms) wrote and were
restored. The others are written the same way but were not exercised. Found while checking: **Drive was set to
Continuous Bracket 2 EV x3**, so A in a stills mode takes a 3-shot bracket until Drive is changed.

The worker used to drop a queued write when a *different* setting was changed right after it (all writes shared one
queue key); writes now only replace earlier writes to the same setting.

**Aperture (2026-09-30):** it did work, just invisibly. Aperture only moves one step per command with 0.9 s
between steps, and the value shown only changed ~2.5 s after the last press, so a burst of presses looked like
nothing; the lens was also wide open (f/1.7), where − cannot go further. Direct test: + went f/1.7 → f/2, − back to
f/1.7. Now the overlay shows the steps still queued ("Aperture f/1.7  +2 steps"), and every camera reply ("Aperture
at limit (f/1.7)", a write and how long it took, errors) goes to the events list and the log. In programs where the
camera picks the aperture (P, Auto, scenes, Movie P / S, ...) aperture is greyed out: a step there is silently ignored,
which in a live run read as "Aperture at limit (f/11)" in Movie P. Aperture is settable in A and M (stills, Movie, S&Q).

**Liveview lag (2026-09-30):** a frame is one GetObject of the whole JPEG, one at a time, so the picture is as old
as that download. Measured: 106 KB frames took 110-470 ms (in the app 4.6 fps); a detailed scene (a tree) gave
220 KB frames taking 0.3-2.4 s (1 fps). The PC's Wi-Fi had **power saving on**: pings to the camera averaged 102 ms
(max 413) instead of a few ms. NetworkManager cannot change it on a live connection; `sudo iw dev wlo1 set
power_save off` does until the next reconnect. The liveview-quality property (0xd26a) is only offered over USB. With it off (`pkexec iw dev
wlo1 set power_save off`): pings 40 ms average (max 152, the rest is the camera's side), frames **97 ms median**
(p90 170) instead of 267, **5.7 fps** instead of 3.3, same scene and ~104 KB frames. Made permanent for the camera's
connection only: `nmcli connection modify <its UUID> 802-11-wireless.powersave 2` (by UUID: `nmcli -g` escapes
the `:` in "DIRECT-mAZ0:Figaro|ZV-E10", and the escaped name is not found).

**Liveview cap raised from 8 to 15 fps (2026-10-04).** The cap was set when the link gave ~5.75 fps, so it never limited
anything then. With power saving off, the camera delivers 9.6 fps flat out (96 ms median per 114 KB frame, p90 158),
and the 8 fps cap was what held the feed back. Measured in the app over 25 s, camera only: cap 8 = 6.6 fps (worker 7.0);
cap 15+ = 7.9 fps (worker 9.7). So frames are on average ~30 ms fresher and less jerky. Camera commands still go first
(the worker pulls a frame only when its queue is empty), so a command now waits at most one frame download (~100 ms)
instead of slipping into an idle gap. The rest of the lag is the frame download itself and the camera's own pipeline,
neither of which can be changed over Wi-Fi (the liveview-quality property 0xd26a is USB only).

## The Wii Remote under Linux

The kernel's `hid-wiimote` driver exposes it as several `/dev/input` nodes (buttons, accelerometer, IR, and
"Nintendo Wii Remote Motion Plus" when an M+ is plugged in — it can be plugged in while running). `common/wiimote.py`
reads them directly like `common/pad.py` does, no packages needed. Things found on this remote (RVL-CNT-01,
`XX:XX:XX:XX:XX:XX`):

- The buttons node is also a **keyboard** (the d-pad sends arrow keys to the desktop). It is grabbed (`EVIOCGRAB`) while
  running; `--no-grab` turns that off.
- The accelerometer is **uncalibrated** in the driver (|g| read ~0.6-0.75 of the textbook 100 units at rest), and the
  factory calibration is only readable through hidraw, which is root-only. Hence the guided calibration.
- The Motion Plus reports ~91 Hz, a zero of several hundred to ~3000 units per axis (up to ~18°/s), and **single-sample
  spikes of ±320000 at rest**; saturated readings are dropped and a lone jump is only believed if the next sample agrees.
- Rumble works through `FF_RUMBLE` on the buttons node (the user has read-write access by ACL); the LEDs are root-only.

## Calibration

`tools/wiimote_check.py --calibrate` (or the button): four still poses on the table (face up, face down, left side,
right side) and two held in the hand (IR end tipped up ~45°, then down ~45°) give each accelerometer axis its offset,
scale and direction. The remote never has to stand on its end (its silicone sleeve would not let it): Y is solved from
the two tilts, since gravity is 1 g long. Checked against a synthetic sensor with swapped axes, flipped signs and
offsets: recovered to ~0.02 g. With an M+, three turns (quarter turn left, lift the IR end, roll onto the left side)
give each gyro axis its direction. The remote buzzes at each captured step.
Saved per remote in `~/.config/remotes/wiimote.json`. Without it the axis signs are guesses and following will be wrong.

## Camera additions (in `../zve10-camera/tools/backends.py`)

- `read()` now also returns `mode` (0x500e) and `movie` (Movie 0x8050-0x8054 and S&Q 0x8059-0x805c → True).
- `shoot_still()`: half press 0xd2c1, full press 0xd2c2, release both (in a `finally`), as SDIOControlDevice 0x9207 — the
  sequence libgphoto2 uses for Sony trigger capture. **Not verified on this body**: written as *properties* these codes
  were inert (zve10-camera docs/04); as controls, they have not been tried.
- `liveview()`: GetObject 0xFFFFC002, JPEG cut out using the dataset's (offset, size) header.
- `CameraWorker` pulls liveview frames when idle (`liveview=True`) and has a `shoot` action (record or picture by mode).

## Live feed off to save the camera's battery (2026-10-04)

Streaming the live feed (~1 MB/s over the camera's Wi-Fi) is this app's main cost to the camera's battery. Without
it the app only reads the settings once a second. **Nunchuk C + Z pressed together** (or the Camera tab's Live view
switch) turns the feed off and on. Zoom, settings, record and the gimbal keep working. The remote buzzes long for off
and short for on. The window shows "live feed off" instead of a frozen last frame (and "no camera feed" while the
camera is gone).

The choice is a saved setting (`liveview` in the Wii Remote config), so it survives a camera reconnect (before, every
new session turned the feed back on) and a restart. `--no-liveview` starts a run with it off. C and Z alone still jump
a menu page. With both pressed, the two jumps cancel and the selected setting is put back. The first live run toggled the feed twice per press (off and back on in the same millisecond) because both
buttons often arrive in one Nunchuk report. Now it toggles once per press and re-arms when either button is let go
(`results/wiimote-20261004-025342.jsonl` has the double toggles).

## Camera Wi-Fi reconnect (2026-10-04)

The point: **switch the camera off between takes to save its battery, then switch it on and carry on.** NetworkManager
alone can't be trusted for this. It falls back to any other saved network, and after 4 failed automatic attempts it
blocks the camera's profile for 5 minutes. The app's explicit `nmcli connection up` isn't subject to either.

If the camera's Wi-Fi drops mid-session, the camera comes back by itself while the gimbal keeps working:

1. **Detect.** The camera worker runs with `watch_link=True`: once connected, its socket times out after 6 s instead of
   25 s. The link counts as lost after three failing camera calls in a row, or after one failure when `ip route get`
   shows the camera's address is no longer directly reachable (the Wi-Fi went away). The worker then stops and the
   window shows `camera LOST (...): reconnecting ...`.
2. **Rejoin.** While the camera can't be reached, `common/camera_wifi.py` checks NetworkManager continuously
   (a scan takes 4–7 s and runs back to back; the camera's port is probed every second). If this
   PC isn't on a camera network, it scans and brings up the strongest saved `DIRECT-...ZV-E10` profile that is
   beaconing. NetworkManager usually falls back to the home Wi-Fi and never switches back by itself. If the PC is on
   the camera's network but the camera has been unreachable for 45 s, the profile is brought up again.
3. **Reconnect.** A new PTP/IP session starts and the liveview resumes. Camera settings live on the body, so they're
   unchanged.

The password comes from the saved profile, so a new camera SSID must be joined once by hand
(`../zve10-camera/tools/wifi_hold.sh join PASSWORD`). `--no-wifi-join` turns off the network switching (the
reconnect still happens). The log records `camera_lost`, `camera_wifi` and `camera_on` events.
`remote.py` and `sony/camera_remote.py` don't have this (their worker keeps `watch_link=False`).

Tested 2026-10-04 without a camera: link-loss detection against a fake backend (both rules), profile matching
(SSIDs with `:` in them), and the rejoin choice with `nmcli connection up` stubbed out.

**Tested end to end 2026-10-04** (`results/wiimote-20261004-021353.jsonl`): the camera, gimbal and Wii Remote were all
disconnected and then reconnected during one run. Camera: the drop was detected at once (`Broken pipe` on liveview).
NetworkManager left the camera's network at +58 s, the app rejoined `DIRECT-mAZ0` at +73 s, and the camera was back
at +74 s with the liveview running. Wii Remote: back within about 1 s. Gimbal: its telemetry stopped from +18 s to
+48 s and then resumed when BlueZ reconnected; B-follow worked straight after, with no restart. There is no gimbal
reconnect code: this relies on BlueZ reconnecting and the existing subscriptions picking the gimbal up again.

## Gimbal Bluetooth reconnect (2026-10-04)

Before this, a Bluetooth drop closed the whole app, camera included: the next command raised `org.bluez.Error.Failed:
Not connected` and the tick's safety net quit (`results/wiimote-20261004-022109.jsonl`). Now, in `gimbal_control.py`:

- A failed write marks the link down and drops the frame. No frames means the gimbal stops by itself.
- A link that dies with nothing being sent is caught too: no telemetry for 3 s and BlueZ says not connected.
- `service_link()` (every tick: the Wiimote app calls it, `iterate()` calls it for `remote.py`/`gimbal_remote.py`)
  asks BlueZ to `Connect()` every 3 s without blocking. Once the gimbal is back, it re-finds the characteristics,
  restarts telemetry and requests the running follow mode again, since a power-cycled gimbal wakes up in its own mode.
  The stored joystick speed survives a power cycle on the gimbal itself.
- Exit with the gimbal gone skips the restore steps instead of timing out on each of them (~17 s).

- A gimbal that is off when the app starts no longer stays off for the session: the app waits for it and runs the
  normal gimbal start (mode, joystick speed) when it appears. A Bluetooth error while attaching (`ATT error: 0x0e`
  right after the link comes up crashed the app once) means "not ready yet, retry". Silence counts as a broken link
  after 5 s (normal telemetry gaps measured up to 3.6 s). `org.bluez.Error.InProgress` on StartNotify means already
  subscribed.

Tested live 2026-10-04 by disconnecting the gimbal from the PC side (`bluetoothctl disconnect`, gimbal still powered):
off at launch, it came up after about 4 s with LOCK confirmed (`results/wiimote-20261004-023153.jsonl`). A drop
mid-session was handled two ways: once by a failed write → `link LOST` → reconnected and LOCK re-confirmed
(`...022946.jsonl`), and once by BlueZ itself, with telemetry back after 3.5 s. The app never quit.

**Power cycles tested 2026-10-04** (`...023332.jsonl`): the gimbal was switched off twice and the camera once during
one run. Both came back and LOCK was re-applied. The camera's Wi-Fi was rejoined by the app (`nmcli` in NetworkManager's
audit log); NetworkManager had fallen back to a different saved network, `CityU-WIFI-24G-T2-P20`. Right after a power-off
BlueZ still says connected for a few seconds, so "reconnected" and the mode request now wait for telemetry to flow;
before that change the first mode request went to a gimbal that was off and failed (`...023713.jsonl` is the re-test).

## Verified / not verified (2026-09-30)

Verified: remote discovery, button edges, rumble upload, battery, M+ hot-plug detection and fusion running on the real
remote; the control logic end to end against the simulated gimbal (sync, follow to within 1°, 3 s store, release after
store does not go-to, go-to arrival, empty slot ignored, camera zoom/select/bump/shoot calls, tilt-steer without M+);
liveview parsing and shoot dispatch against a fake camera; the window in preview and with both devices absent.

Live on the gimbal (2026-09-30, gimbal only, four runs; logs `results/wiimote-20260930-*.jsonl`): sync, follow,
3 s store, go-to to both slots (including +41° pitch), the Settings tab, and restore on exit all work; the loop history
is above. The remote's calibration: |g| = 1.00 at rest, signs as designed.

**Nunchuk and local follow (2026-09-30):** the Nunchuk node, its resting stick value and C / Z detection were read on
the real remote; stick driving (idle, cancelling a go-to, shifting the aim while following) and global vs local
follow pass against the simulated gimbal. Not yet run on the real gimbal, and the stick's up = +Y was taken from the
driver's source, not checked by pushing it.

**Camera (2026-09-30, first run with it):** the camera is now retried every 3 s until it answers (the first
live run started before its PC Remote was listening and gave up). Connected over Wi-Fi Direct (192.168.122.1): liveview
shows in the window, shoot mode (PHOTO, M) and ISO / shutter / aperture read correctly. Liveview ran at ~1 fps: frames
were ~220 KB each (0.3-2.4 s per GetObject at -66 dBm, 39 Mbit/s link), against ~50 KB and 5.75 fps in zve10-camera.
Zoom, setting changes and A (record / photo) through the remote are still untested.

**Not verified:** the simplified loop (global speed curve) on the real gimbal, anything on the camera (not reachable over Wi-Fi during this
work), `shoot_still()` on the ZV-E10, and liveview through the worker on the real camera.
