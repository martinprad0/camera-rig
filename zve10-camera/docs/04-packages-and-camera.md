# The toolkit, option by option, and what each part can make the camera do

Rig: Sony ZV-E10, firmware 2.01, USB 2.0, Menu → Setup → USB → USB Connection =
**PC Remote**. Everything below was measured on this body on 2026-09-20/21, not
read off a datasheet. Where a feature is offered by the software but refused by
the camera, it says so — that distinction is the whole point of this file.

Read [the warnings](#warnings-how-this-camera-gets-wedged) before running
anything that writes.

---

## Warnings: how this camera gets wedged

These are not hypothetical. The first one already happened.

### 1. Never write properties in an unpaced loop

**This froze the camera.** An early harness fired roughly 350 property writes in
two minutes with no delay between them. libgphoto2 segfaulted, left a PTP
session open, writes silently stopped landing, and the body locked up while
still enumerated on USB. Recovery was: unplug, power switch off, **pull the
battery**.

The fix is pacing, and it is reliable — every run since has used
`--delay 0.25` or more and none has frozen. Rules that have held up:

* **at least 250 ms between writes**, and 400 ms if you are changing modes
* **cap the total** number of writes per run (`--budget`)
* **watchdog every write**; if one takes more than ~6 s, stop the run
* **read something cheap between properties** (`batterylevel`) as a liveness
  check, and abort the moment it stops answering
* **flush samples to disk as you take them**, so a crash still leaves evidence

### 2. Restore from a separate process, never from a `finally` block

libgphoto2's Sony driver has segfaulted **three times** in this project, twice
of them *during* restore, which left the camera changed with no record of what
it had been. An in-process `finally` is not a safe place to put recovery.

`tools/restore_run.py` and `tools/restore_golden.py` therefore drive **one
property per child process**. A segfault then costs one property instead of the
whole restore. Write the original values to a sidecar file *before* the first
write, not at the end.

### 3. Never call `get_config()` once per node, and do not churn sessions

Two more reproducible segfaults, both about *rhythm* rather than any particular
property:

* **Eight back-to-back full-tree reads crash the driver.** A helper that did
  `camera.get_config().get_child_by_name(n)` for each of eight nodes segfaulted
  every time; reading all eight off a single cached `get_config()` never has.
  Fetch the tree once, read what you need off it, refetch only after a write.
* **Opening a new session ~1.5 s after the last one closed crashes it too.**
  Four probe children spawned in quick succession died at exit 139; the same code
  with several seconds between sessions runs clean. Leave **5 s or more** between
  sessions, and prefer one long session to many short ones.

### 4. Do not touch these

| Node | Why |
|---|---|
| `d2ca` FormatMedia | **Erases the card.** No confirmation, no undo. |
| `bulb` | Opens the shutter for an unbounded time. |
| `opcode` (`/main/actions/opcode`) | Sends an arbitrary PTP opcode you supply. No validation, no undo; this is the one node that can do something the camera has no menu item to reverse. |
| `d223` Date/Time Set | Silently rewrites the clock, and with it every later EXIF timestamp. |
| `d24f` Interval REC Model | Can start an unattended timelapse that keeps shooting after your process exits. |
| `d2d5` / `d2d6` HFR Standby / Cancel | Puts the body into high-frame-rate standby. |

### 5. Shoot-mode changes are not reversible

Moving `expprogram` between stills, `Movie` and `Movie S&Q Motion` re-derives
the exposure triple, drive mode and file format, and setting it back to `M`
does **not** restore them. Record those four separately and restore them
explicitly, in this order: `expprogram`, `f-number`, `shutterspeed`, `iso`.

### 6. Settings drift across short sessions

Many quick `init()` / `exit()` cycles nudge exposure settings on their own.
Prefer one long session over many short ones, and verify against a known-good
snapshot (`tools/restore_golden.py --check`) rather than trusting that you put
everything back.

### 7. A held shutter button must be released in a `finally`

`0xd2c2` ShutterRelease is a latch. It happens to be inert on this body (see
below), but on a model where it works, leaving it pressed means the camera keeps
shooting after your process has exited.

---

## Four camera behaviours that will mislead you

These are properties of the ZV-E10 + libgphoto2 combination, not of any one
package, and every one of them produced a wrong conclusion in this project
before it was pinned down.

### The first property write after `init()` is silently discarded

Reproduced cleanly: in a fresh session, write #1 never lands regardless of which
property or value it is, and writes #2 onwards land normally.

```
write#1 'Continuous Shooting Hi'           -> NEVER (still 'Continuous Bracket 2.0 EV')
write#2 'Single Shot'                      -> visible 230 ms
write#3 'Continuous Shooting Lo'           -> visible 595 ms
write#4 'Single Shot'                      -> visible 490 ms
```

This single effect produced *seven* false "this property is locked" results
before it was found, because each test wrote its one gate value as the first
write of its session. **Spend write #1 on a no-op** — write a property's current
value back to itself — then start measuring.

### Reads lag writes by 300–1000 ms

`set_single_config` returns in 4–15 ms, but reading the value straight back
returns the **old** one. Write `expprogram=A`, read, and you get `M`.

So `set_config` returning is *acknowledgement*, not *effect*. Two distinct
latencies, and a controller needs both: `accept_ms` (when you may send the next
command) and `settle_ms` (when the setting is actually live and a frame shot now
would use it). Verify by polling `wait_for_event()` and re-reading until the
value matches — never by sleeping a fixed 400 ms, which reports false mismatches.

### An invalid choice string is a silent no-op

libgphoto2 accepts a RADIO/MENU value that is not in the choice list, returns
success, and does nothing. Setting white balance to `"Color Temperature"` did
nothing for a whole run; the actual choice is `"Choose Color Temperature"`.

The tell is a suspiciously **fast** write. Creative Style (`0xd240`) timed
**0.10 ms** — below the ~1 ms wire floor, so nothing was ever sent. Always read
the choice list from the camera and compare against it; always read back.

### Property reads through libgphoto2 are cached, not measured

`get_single_config` answers from the driver's own cache in ~12 µs. That is not a
camera measurement and not a USB round trip. Real numbers: full tree read
`get_config()` 430–570 ms; raw PTP `GetDeviceInfo` median **2.16 ms**, which is
the actual floor of the control channel.

---

## The packages

### `python-gphoto2` 2.6.4 — the primary interface

**This is the one that matters.** Installed with `pip3.11 --user`; Fedora does
not package it.

The wheel **bundles its own libgphoto2 2.5.34**, which is newer than anything on
this machine. That is not a detail — it is the single biggest capability
difference in the toolkit:

| | libgphoto2 | nodes exposed on this ZV-E10 |
|---|---|---|
| `gphoto2` CLI (Fedora) | 2.5.33 | **113** |
| `python-gphoto2` 2.6.4 | **2.5.34** | **141** |

The 28 extra nodes include `focusarea`, `spotfocusarea`, `jpegquality`, `dro`,
`focusmagnifier`, `liveviewsettingeffect`, `pcsaveimgsize` and `pcsaveimgformat`.
**Prefer the Python bindings over the CLI for anything exploratory** — the CLI
literally cannot see Focus Area on this body.

#### What the API surface does here

| Call | Works? | Notes |
|---|---|---|
| `Camera().init()` / `.exit()` | yes | one session per run; churn causes setting drift |
| `get_config()` | yes | full tree, **430–570 ms**, 141 nodes |
| `gp_camera_get_single_config()` | yes | **cached, ~12 µs** — not a measurement |
| `gp_camera_set_single_config()` | yes | accept 4–15 ms idle, 20–60 ms under load; effect 300–1000 ms later |
| `capture_preview()` | yes | **the only image path that works.** 1024×680 JPEG, 30 fps |
| `trigger_capture()` | yes | **the only way to fire the shutter.** 33–66 ms |
| `capture(GP_CAPTURE_IMAGE)` | **no** | `[-1] Unspecified error` — it fires, then fails trying to download |
| `wait_for_event()` | partly | only `GP_EVENT_UNKNOWN` ever arrives; no `FILE_ADDED`, no `CAPTURE_COMPLETE` |
| `get_storageinfo()` | **no** | `[-1] Unspecified error` — the card is not exposed |
| `folder_list_files()` | **no** | **0 objects**, at every depth |
| `file_get()` | n/a | nothing to address |
| `get_abilities()` | yes | driver "Sony ZV-E10 (Control)" |

#### The option surface, by group

141 nodes: `other` 103, `capturesettings` 18, `actions` 8, `status` 7,
`imgsettings` 4, `settings` 1. Full list in
[Appendix: every node](#appendix-every-node). The ones that do something:

**Exposure — all work, and they are the cheapest writes on the body**

`iso` · `shutterspeed` · `f-number` · `exposuremetermode` · `dro`
· `d200` (PC-remote exposure compensation, ±3.0 EV in 0.5 EV steps)

`exposurecompensation` is read-only in `M` and **stays read-only in `P`** —
tested, it does not unlock. Use `d200` instead.

**Image — all work**

`imagequality` (RAW / RAW+JPEG / JPEG) · `jpegquality` (X.Fine / Fine / Std)
· `imagesize` (Large / Medium / Small) · `aspectratio` (4 options)
· `whitebalance` (15 options) · `d210` CC filter (57 steps) · `d21c` AB filter
(164–220 step 2) · `d23f` Picture Profile

`colortemperature` is read-only and does **not** unlock when white balance is
set to `Choose Color Temperature`. `d240` Creative Style is a **silent no-op**,
locked out while a Picture Profile is active.

**Focus**

| Node | Verdict |
|---|---|
| `focusmode` (Manual / AF-A / AF-C / DMF / Automatic) | works, but it is the **slowest write on the camera** — blocks ~1.15 s inside the call |
| `focusarea` (Wide / Zone / Flexible Spot / 2× Lock-on AF) | works, 47 ms |
| `spotfocusarea` (TEXT, `"x y"`) | **works, 55 ms** — this is tap-to-focus |
| `/main/actions/autofocus` | **works** — 36 ms to send, focus locks at **1024 ms** (`d213` 1→3) |
| `/main/actions/manualfocus` (−7…+7) | accepted, **inert** — focal position never moves |
| `d2dc` AF Area Position | **segfaults libgphoto2** (exit 139). Degenerate 0..0 range. Do not read or write. |
| `d2d1` Manual Focus Adjust | **segfaults libgphoto2** (exit 139). Same shape. |
| `d2dd` Zoom Operation | **segfaults libgphoto2 on READ** once `d25b` Zoom Enable Status is `1`. Writing is safe but inert. Never read it. |

**Drive and capture**

`capturemode` — 36 options, all selectable: Single Shot, Continuous Lo/Mid/Hi/Hi+,
self-timers, and 19 bracket programs including `Continuous Bracket 2.0 EV 3 Img.`

But see [what capture can and cannot do](#what-capture-can-and-cannot-do): the
drive mode is selectable and largely **does not change what a PC-driven trigger
produces**.

**Shoot mode — stills / Movie / S&Q all switchable over USB, confirmed**

`expprogram` carries all 25 modes: stills `P`/`A`/`S`/`M`, `Movie (P/A/S/M/Scene)`,
`Movie S&Q Motion (P/A/S/M)`, plus the scene programs. Transitions verified by
readback, not just by the write returning:

| Transition | settle |
|---|---|
| `M` → `Movie (M)` → `Movie S&Q Motion (M)` | 939 ms |
| `Movie S&Q Motion (M)` → `M` | 1851 ms |

So a PC can drive the Photo / Movie / S&Q switch. **But it is a one-way door for
everything else:** crossing into Movie or S&Q re-derives the exposure triple,
drive mode and file format, and coming back to `M` does not restore them.
Snapshot those four and restore them explicitly — `tools/restore_golden.py` does.

**Movie**

`/main/actions/movie` works. `d241` Movie File Format (2 options) and `d242`
Movie Recording Setting (4 options — the video quality) both work, ~54 / 58 ms.
`d21d` Movie Recording State is the read-back that tells you whether the body is
actually rolling — and it matters, because the start call returns in 4 ms while
the camera starts recording **3.8 seconds later**.

**Zoom — works, once the body is in a state where zoom is legal**

This surface looks dead in the default state and is not. On the ZV-E10 the zoom
available to a prime lens is Clear Image / Digital Zoom, a sensor crop, and the
camera refuses it for RAW stills because you cannot crop a raw file. Read the
tree in RAW and you get `d25b` Zoom Enable Status `0`, `d25f` Zoom Setting
read-only, `d25c` Zoom Scale with a degenerate `1000..1000` range — which reads
exactly like "this camera cannot zoom over USB". It can.

Put it in **stills with File Format = JPEG** (or Movie / S&Q) and the same nodes
change shape:

| Node | RAW stills | JPEG stills |
|---|---|---|
| `d25b` Zoom Enable Status | `0` | **`1`** |
| `d25f` Zoom Setting | `1`, read-only | **`3`, writable** |
| `d25c` Zoom Scale | `1000..1000`, read-only | **`1000..2000` step 100, writable** |
| `d2dd` Zoom Operation | `0..0` | `0..0` (stays inert) |

**`d25c` Zoom Scale is the zoom control.** Units are thousandths of a
magnification: `1000` = 1.0×, `2000` = 2.0×. `d25f` Zoom Setting picks how far it
may go:

| `d25f` | Mode | Zoom Scale range | Magnification |
|---|---|---|---|
| `1` | Optical Zoom Only | *n/a on a prime* | 1.0× |
| `3` | Clear Image Zoom | 1000–2000 step 100 | **1.0× – 2.0×** in 0.1× steps |
| `4` | Digital Zoom | 1000–4000 step 100 | **1.0× – 4.0×** in 0.1× steps |

Measured on a 25 mm prime: writing `d25c` accepts in **2.6–17.7 ms** and settles
in **250–840 ms**. Switching `d25f` from Clear Image to Digital Zoom confirmed in
**1077 ms**. `capture_preview()` frames change with each step, so liveview
reflects the crop — proof frames in `results/frames/zoom-*.jpg`.

`d25d` Zoom Bar Info encodes the position as `0x1000000 + n` where *n* is 0–100
across whatever range is currently active, so it is a bar position, not an
absolute magnification. `d260` Zoom Type Status and `zoom` / `d214` stay
read-only; `d2dd` Zoom Operation stays degenerate and is never usable — do not
write it, a degenerate RANGE widget segfaults the driver.

**With the power-zoom kit lens (E PZ 16-50) mounted, none of this works** —
and crop zoom stops working too. `d25c` writes are accepted and ignored; `d2dd`
writes are accepted and the lens never moves; `zoom` and `d214` stay read-only.
Only `d25f` Zoom Setting remains writable, and it still reshapes `d25c`'s range
(Optical Only collapses it to 1.00×..1.00×), so the camera is listening — just
not obeying.

The body does detect the lens: `d260` Zoom Type Status goes `1` → `4`, the zoom
bar's high byte goes `0x1000000` → `0x2000000`, `focalposition` goes `0` → `100`,
and the `f-number` choice list is rebuilt from f/1.7…f/16 to **f/3.5…f/22**.
That last point matters beyond zoom: **aperture is a lens-derived enum**, so
restoring a saved aperture string must be resolved against the mounted lens.

Best reading: with a power-zoom lens the camera treats zoom as one continuous bar
beginning with the optical stage, to be stepped along rather than jumped into, and
`d25c` is only honoured when there is no optical stage. Driving the motor is
Sony's `SDIOControlDevice` (0x9207) territory, which libgphoto2 surfaces as the
one node that is both inert and fatal to read. So this is most likely a **driver
limitation, not a camera limitation** — Imaging Edge does drive PZ lenses.

Whether zoom position is even *observable* is still open: run
`tools/watch_lens.py` and work the zoom lever.

**Button emulation — offered, and inert on this body**

`d2c1` ShutterHalfRelease · `d2c2` ShutterRelease · `d2c7` RequestOneShooting
· `d2c3` AELButton · `d2c9` FELButton · `d2d9` AWBLButton

All accept writes and return success in 19–48 ms. **None of them fires the
shutter.** Tested with press=2/release=1, press=1/release=2, and half-press
combined with full-press: the card's remaining-shot counter did not move once.
`trigger_capture()` in the same session moved it immediately. Treat this whole
family as unavailable here and use `trigger_capture()`.

**Read-only telemetry worth polling**

`batterylevel` (`36%` → `32%` over this session's testing) · `d251` Device
Overheat Status (stayed `0` throughout, including movie recording) · `d249`
Media SLOT1 Remaining Shots — **the only reliable frame counter on this
transport** · `d215` Objects in memory (stayed `0`, confirming nothing is ever
buffered for the PC) · `d213` Focus Indication · `d25c` Zoom Scale
· `d23d` Pixel Shift Shooting Progress · `d248` Media SLOT1 Status

**Present but locked on this body**

`pcsaveimgsize` and `pcsaveimgformat` are read-only and do **not** unlock when
`capturetarget` is changed — consistent with the finding below. `d235` Manual
Focus Adjust Enabled, `d25f` Zoom Setting, and the `d271`–`d276` Settings /
FTP Save-Read family are all read-only. `5004` Compression Setting appears in
`--summary` but is absent from the config tree.

---

### `gphoto2` CLI 2.5.28 (with Fedora's libgphoto2 2.5.33)

Useful for first contact and nothing else, because it sees 28 fewer nodes.

| Option | Use |
|---|---|
| `--auto-detect` | is the camera on the bus and in PC Remote mode |
| `--summary` | look for `Capture` in Device Capabilities |
| `--abilities` | which operations the driver claims |
| `--list-all-config` | the tree — but the **short** version; use `tools/inventory.py` instead |
| `--get-config <name>` / `--set-config <name>=<v>` | one-off pokes |

`tools/probe-usb.sh` wraps the read-only ones. It also does the thing you will
otherwise forget: **release GVFS**. `gvfsd-gphoto2` claims the PTP interface the
moment a desktop session sees the camera and then nothing else can open it —
`gio mount -s gphoto2`, and `pkill -f gvfsd-gphoto2` if that is not enough.

---

### `pyusb` 1.3.1 — raw PTP, for measuring the floor

Imports as `usb`, not `pyusb`. Used by `tools/bench/raw_ptp.py` to put 12-byte
PTP containers on the bulk endpoints directly, which is the **only** way to get
a true latency number — everything through libgphoto2 is either cached or
batched.

Result: `GetDeviceInfo` min 0.91 / **median 2.16** / p95 5.42 / max 9.42 ms.
That is the control channel's floor.

Limits and hazards:

* **Vendor properties `0xd2xx` pipe-stall** a plain `GetDevicePropValue`. They
  are gated behind Sony's SDIOConnect handshake (`0x9201` / `0x9202` / `0x9205`),
  which libgphoto2 performs and this script deliberately does not. On this body
  the standard `0x5xxx` properties stall too.
* **A stalled bulk endpoint stays stalled** and poisons the *next* run —
  `OpenSession` itself then fails with a pipe error. Always `clear_halt()` both
  endpoints on open, and keep `dev.reset()` as a fallback.
* Nothing else may hold the interface. Quit gphoto2 and release GVFS first.
* Tolerate `0x201E` SESSION_ALREADY_OPEN rather than bailing.

---

### `v4l-utils` 1.32.0 + `uvcvideo` — transport B, a different camera entirely

USB Streaming mode (not PC Remote) makes the body a UVC webcam. Independent of
everything above: no PTP, no settings control, **720p30 hard cap**. `v4l2-ctl
--list-devices`, `--list-formats-ext`, `--all`. `v4l2loopback` if you need to
fan the stream out. You cannot have this and PC Remote at the same time — it is
a menu switch.

---

### `opencv-python` 4.12.0 and `pillow` 12.0.0 — frame handling

For decoding what `capture_preview()` returns, measuring real frame dimensions,
and writing video out.

**These two are why this project must never run `pip install --upgrade`.** They
live in a `~/.local/lib/python3.11/site-packages` shared with ~330 other
packages, including torch, librosa, numba, demucs and spotdl. An `--upgrade`
took numpy to 2.4.6 and broke numba (needs `<2.4`) and opencv (needs `<2.3`);
installing `opencv-python-headless` alongside `opencv-python` then broke `cv2`
outright, because both own the same package directory and removing one deletes
shared files.

Pinned and working: `numpy==2.2.6`, `pillow==12.0.0`,
`opencv-python==4.12.0.88`. `env/setup.sh` prints `pip check` before and after
and never passes `--upgrade`. Also: **do not install Fedora's `python3-*`
packages** for this — they are built against 3.14, and `python3-opencv` drags in
GDAL and over 1 GB of `proj-data-*`.

---

### `wireshark-cli` / `tcpdump` — transport C, not yet started

For watching what a phone app does over Wi-Fi PTP-IP, which is the fastest route
to understanding the parts of the protocol libgphoto2 does not implement. Also
`nmap`, `iproute`, `iw` for finding the camera's AP and confirming the link rate.

### The rest

`usbutils` (`lsusb -v` — descriptors, `bcdUSB 2.10`, endpoint sizes, 500 mA)
· `libusb1-devel`, `libgphoto2-devel`, `python3.11-devel`, `gcc`,
`pkgconf-pkg-config` (build deps for the bindings) · `jq` (the JSON-lines
results) · `git`.

---

## What capture can and cannot do

This is the headline limit of PC Remote on a ZV-E10, and it took the whole
session to establish.

**The shutter works.** `trigger_capture()` fires reliably, 33–66 ms per call,
one frame per call, confirmed by the card's remaining-shot counter falling by
exactly one each time (4869 → 4858 across this session's testing).

**The image cannot be transferred.** Three independent confirmations:

1. `capturetarget` offers `sdram` and `card+sdram`, and **refuses both.** Tested
   with the dropped first write accounted for and a 6-second settle window: only
   `card` ever takes.
2. `get_storageinfo()` fails with `[-1]`, and `folder_list_files()` returns
   **0 objects** at every depth. The card is invisible.
3. `d215` Objects in memory stays `0`, and no `FILE_ADDED` event ever arrives.

`camera.capture(GP_CAPTURE_IMAGE)` fails with `[-1] Unspecified error` for
exactly this reason: it fires the shutter, then cannot fetch the result.
`pcsaveimgsize` / `pcsaveimgformat` — the properties that would control PC
saving — are read-only and do not unlock.

**So on transport A, the only image data that reaches the PC is the liveview
stream.** Frames land on the card; you retrieve them later over Mass Storage or
by pulling the card.

### Liveview is the image ceiling

| `d26a` Live View Image Quality | Resolution | fps | Throughput | % of USB 2.0 |
|---|---|---|---|---|
| `2` (default) | **1024×680** | **29.96** | **9.24 Mbit/s** | 1.93% |
| `1` | 640×424 | 30.54 | 3.97 Mbit/s | 0.83% |

Frame rate is pinned at 30 either way; the setting only changes resolution, so
the ceiling is **the camera's encoder, not the bus.** Using under 2% of USB 2.0
means bandwidth is nowhere near the constraint — there is no point moving to
USB 3 or tuning the transfer for this.

### PC-driven frame rate tops out near 2 fps

The release cannot be held over USB, so the rate is set by how fast you can
issue triggers — and the body ignores triggers while it is busy:

| Trigger spacing | Triggers sent in 2 s | Frames written | Effective |
|---|---|---|---|
| 150 ms | 10 | 4 | **2.0 fps** |
| 300 ms | 6 | 2 | 1.0 fps |
| 500 ms | 4 | 2 | 1.0 fps |
| 800 ms | 3 | 2 | 1.0 fps |

Hammering as fast as the bus allows is worse, not better: **14 triggers in
1.02 s produced 1 frame.** Against the ZV-E10's 11 fps mechanical burst, PC
Remote gets you roughly a fifth of it.

And the drive mode does not rescue this. With `Continuous Bracket 2.0 EV 3 Img.`
selected and confirmed, one `trigger_capture()` produced **one** frame, not
three. Bracketing over USB means issuing three separately-metered triggers
yourself.

### Movie: instant to command, seconds to obey

| | Call returns | Body actually does it |
|---|---|---|
| Start recording | **4.0 ms** | **3817 ms** (`d21d` 0→1) |
| Stop recording | **9.0 ms** | **3077 ms** (`d21d` 1→0) |

A ~1000× gap between acknowledgement and effect. If you need to know when
recording actually started, you must poll `d21d` — the return value tells you
nothing. `d251` Device Overheat Status stayed `0` throughout.

---

## Latency, clustered by order of magnitude

Two numbers per property. **accept** = the `SetDevicePropValue` round trip, what
limits your command rate. **settle** = until the body reports the new value,
what limits when a frame will use the setting.

### ~1 ms — the wire floor

| Operation | min | median | p95 | max |
|---|---|---|---|---|
| raw PTP `GetDeviceInfo` | 0.91 | **2.16** | 5.42 | 9.42 |

### ~10 ms — accepting a command (idle body)

| Property | accept median | settle median |
|---|---|---|
| DRO | 3.7 | 795 |
| Aperture | 4.2 | 298 |
| Focus Area | 4.3 | 784 |
| White Balance | 6.3 | 799 |
| File Format | 8.3 | 788 |
| Shoot Mode (stills) | 9.0 | 1439 |
| Metering Mode | 9.3 | 828 |
| ISO | 9.8 | 848 |
| Aspect Ratio | 10.5 | 969 |
| Shutter Speed | 14.3 | 360 |

### ~20–60 ms — accepting a command while the body is still digesting the last one

The same writes, issued back to back at 300 ms spacing. This is the number you
actually hit in a sweep, and the ~3–5× penalty over the idle case is queueing.

| Operation | median | | Operation | median |
|---|---|---|---|---|
| Capture Target | 22.4 | | Focus Area (vendor `d22c`) | 28.1 |
| Live View Setting Effect | 24.2 | | Wireless Flash | 28.2 |
| PC-Remote Exp. Comp. (`d200`) | 24.5 | | Live View Image Quality | 28.8 |
| Metering Mode | 20.8 | | Aspect Ratio (vendor `d211`) | 29.0 |
| File Format (RAW/JPEG) | 24.4 | | WB CC Filter | 29.2 |
| D-Range Optimizer | 25.6 | | File Format Still (vendor) | 29.7 |
| Exposure Program | 25.9 | | JPEG Quality | 31.0 |
| Image Size | 26.5 | | DRO / Auto HDR | 31.6 |
| Drive Mode | 27.0 | | Picture Profile | 31.8 |
| Aspect Ratio | 27.6 | | `d247` (unidentified) | 34.3 |
| White Balance | 29.6 | | ISO (vendor `d21e`) | 35.5 |
| Flash Mode | 29.9 | | WB AB Filter | 37.2 |
| Liveview frame (1024×680) | 33.6 | | Movie File Format | 54.4 |
| **`trigger_capture()` (shutter)** | **33.8–65.6** | | Movie Recording Setting | 57.9 |
| Half press (`d2c1`, inert) | 19.1 | | Focus Area (named) | 47.3 |
| Full press (`d2c2`, inert) | 47.9 | | Spot Focus Area (tap-to-focus) | 55.5 |

Shoot-mode transitions, same band: within stills 41.4, stills→movie 39.9,
movie→S&Q 44.5, stills→S&Q 69.3.

**Note the named-vs-vendor gap.** The same logical setting is consistently
cheaper through its vendor code than through libgphoto2's named node, because
the named node does extra validation: ISO 35.5 (`d21e`) vs 9.0 (`iso`), Focus
Area 28.1 (`d22c`) vs 47.3 (`focusarea`), Aspect Ratio 29.0 (`d211`) vs 40.5
(`aspectratio`). If you are optimising a control loop, write the vendor code.

### ~100 ms – 1 s — bulk reads, settle times, and the tails

| Operation | min | median | max |
|---|---|---|---|
| Full config tree read (141 nodes) | 369 | **430–570** | 830 |
| Property settle (most properties) | 298 | **~800** | 969 |

Long tails in this band: Metering Mode max 1262.9 · `d247` p95 521.7 · Aspect
Ratio max 398.7 · Image Size max 379.0 · stills→S&Q max 337.5.

### ~1 s — hardware re-initialisation

| Operation | median |
|---|---|
| **Focus Mode write** (blocks inside the call) | **1152–1440** |
| **Autofocus lock** (`actions/autofocus` → `d213`) | **1024** |
| Shoot Mode settle | 1439 |

Focus Mode inverts the usual pattern: accept **1152 ms**, settle **37 ms**. The
lens work happens synchronously, so by the time the call returns it is already
done.

### ~3–4 s — movie transport

| Operation | call | effect |
|---|---|---|
| Movie start | 4.0 | **3817** |
| Movie stop | 9.0 | **3077** |

### Below the wire floor — these are not measurements

Anything under ~1 ms never reached the camera.

| Operation | median | What it really is |
|---|---|---|
| `get_single_config` read | **0.012** | libgphoto2's cache |
| Creative Style (`d240`) write | **0.10** | silently discarded — locked out by Picture Profile |

---

## Appendix: every node

141 nodes as `python-gphoto2` 2.6.4 / libgphoto2 2.5.34 sees them on this body.
Access is as reported **in the state the camera was in when this was captured** —
several `ro` entries are mode-dependent rather than permanently read-only.
Regenerate with `tools/inventory.py`.

| group | node | label | type | access | options |
|---|---|---|---|---|---|
| actions | `autofocus` | Auto-Focus | TOGGLE | rw | - |
| actions | `bulb` | Bulb Mode | TOGGLE | rw | - |
| actions | `capture` | Capture | TOGGLE | rw | - |
| actions | `focusmagnifier` | Focus Magnifier | RADIO | rw | 4 choices |
| actions | `manualfocus` | Manual-Focus | RANGE | rw | -7..7 step 1 |
| actions | `movie` | Movie Capture | TOGGLE | rw | - |
| actions | `opcode` | PTP Opcode | TEXT | rw | - |
| actions | `spotfocusarea` | Spot Focus Area | TEXT | rw | - |
| capturesettings | `aspectratio` | Aspect Ratio | RADIO | rw | 4 choices |
| capturesettings | `capturemode` | Still Capture Mode | RADIO | rw | 36 choices |
| capturesettings | `dro` | DRange Optimizer | RADIO | rw | 14 choices |
| capturesettings | `exposurecompensation` | Exposure Compensation | RADIO | ro | 21 choices |
| capturesettings | `exposuremetermode` | Exposure Metering Mode | RADIO | rw | 6 choices |
| capturesettings | `expprogram` | Exposure Program | RADIO | rw | 25 choices |
| capturesettings | `f-number` | F-Number | RADIO | rw | 15 choices |
| capturesettings | `flashmode` | Flash Mode | RADIO | rw | 5 choices |
| capturesettings | `focalposition` | Focal Position | RANGE | ro | 0..100 step 1 |
| capturesettings | `focusarea` | Focus Area | RADIO | rw | 5 choices |
| capturesettings | `focusmode` | Focus Mode | RADIO | rw | 5 choices |
| capturesettings | `imagequality` | Image Quality | RADIO | rw | 3 choices |
| capturesettings | `jpegquality` | JPEG Quality | RADIO | rw | 3 choices |
| capturesettings | `liveviewsettingeffect` | Live View Setting Effect | RADIO | rw | 2 choices |
| capturesettings | `pcsaveimgformat` | RAW+J PC Save Image | RADIO | ro | 6 choices |
| capturesettings | `pcsaveimgsize` | PC Save Image Size | RADIO | ro | 2 choices |
| capturesettings | `shutterspeed` | Shutter Speed | RADIO | rw | 37 choices |
| capturesettings | `zoom` | Zoom | RANGE | ro | 0..4294.97 step 1 |
| imgsettings | `colortemperature` | Color Temperature | RANGE | ro | 2500..9900 step 100 |
| imgsettings | `imagesize` | Image Size | RADIO | rw | 3 choices |
| imgsettings | `iso` | ISO Speed | RADIO | rw | 32 choices |
| imgsettings | `whitebalance` | WhiteBalance | RADIO | rw | 15 choices |
| other | `5005` | White Balance | MENU | rw | 15 choices |
| other | `5007` | F-Number | MENU | rw | 15 choices |
| other | `500a` | Focus Mode | MENU | rw | 5 choices |
| other | `500b` | Exposure Metering Mode | MENU | rw | 6 choices |
| other | `500c` | Flash Mode | MENU | rw | 5 choices |
| other | `500e` | Exposure Program Mode | MENU | rw | 25 choices |
| other | `5010` | Exposure Bias Compensation | MENU | ro | 21 choices |
| other | `5013` | Still Capture Mode | MENU | rw | 36 choices |
| other | `d200` | DOC Compensation | MENU | rw | 13 choices |
| other | `d201` | DRangeOptimize | MENU | rw | 14 choices |
| other | `d203` | Image size | MENU | rw | 3 choices |
| other | `d20d` | Shutter speed | MENU | rw | 36 choices |
| other | `d20e` | Battery Level Indicator | MENU | ro | - |
| other | `d20f` | Color temperature | RANGE | ro | 2500..9900 step 100 |
| other | `d210` | CC Filter | MENU | rw | 57 choices |
| other | `d211` | Aspect Ratio | MENU | rw | 4 choices |
| other | `d213` | Focus Indication | MENU | ro | - |
| other | `d214` | Zoom | RANGE | ro | 0..4.29497e+09 step 1 |
| other | `d215` | Objects in memory | RANGE | ro | 0..65535 step 1 |
| other | `d217` | AELock Indication | MENU | ro | - |
| other | `d218` | Battery Level | MENU | ro | 102 choices |
| other | `d21b` | Picture Effect | MENU | ro | 34 choices |
| other | `d21c` | AB Filter | RANGE | rw | 164..220 step 2 |
| other | `d21d` | Movie Recording State | MENU | ro | 3 choices |
| other | `d21e` | ISO | MENU | rw | 32 choices |
| other | `d21f` | FELock Indication | MENU | ro | - |
| other | `d221` | Live View Status | MENU | ro | - |
| other | `d222` | Capture Target | MENU | rw | 3 choices |
| other | `d223` | Date/Time Set | TEXT | rw | - |
| other | `d22a` | PTP Property 0xd22a | MENU | ro | - |
| other | `d22c` | Focus Area | MENU | rw | 5 choices |
| other | `d231` | Live View Setting Effect | MENU | rw | 2 choices |
| other | `d235` | Manual Focus Adjust Enabled | MENU | ro | 2 choices |
| other | `d236` | PTP Property 0xd236 | MENU | ro | 2 choices |
| other | `d23d` | Pixel Shift Shooting Progress | MENU | ro | - |
| other | `d23e` | PTP Property 0xd23e | MENU | ro | - |
| other | `d23f` | Picture Profile | MENU | rw | 11 choices |
| other | `d240` | Creative Style | MENU | rw | 7 choices |
| other | `d241` | File Format Movie | MENU | rw | 2 choices |
| other | `d242` | Recording Setting Movie | MENU | rw | 4 choices |
| other | `d243` | PTP Property 0xd243 | MENU | ro | - |
| other | `d244` | PTP Property 0xd244 | MENU | ro | - |
| other | `d245` | PTP Property 0xd245 | MENU | ro | - |
| other | `d246` | PTP Property 0xd246 | MENU | ro | - |
| other | `d247` | PTP Property 0xd247 | MENU | rw | 8 choices |
| other | `d248` | Media SLOT1 Status | MENU | ro | - |
| other | `d249` | Media SLOT1 Remaining Shots | RANGE | ro | 0..4.29497e+09 step 1 |
| other | `d24a` | Media SLOT1 Shooting Time | RANGE | ro | 0..4.29497e+09 step 1 |
| other | `d24c` | Focal Position | MENU | ro | 1 choices |
| other | `d24e` | AWB Lock Indication | MENU | ro | - |
| other | `d24f` | Interval REC Model | MENU | rw | 2 choices |
| other | `d250` | Interval REC Status | MENU | ro | - |
| other | `d251` | Device Overheat Status | MENU | ro | 3 choices |
| other | `d252` | Jpeg Quality | MENU | rw | 3 choices |
| other | `d253` | File Format Still | MENU | rw | 3 choices |
| other | `d254` | Focus Magnifier Setting | MENU | rw | 4 choices |
| other | `d259` | PTP Property 0xd259 | MENU | ro | - |
| other | `d25b` | Zoom Enable Status | MENU | ro | 2 choices |
| other | `d25c` | Zoom Scale | RANGE | ro | 1000..1000 step 100 |
| other | `d25d` | Zoom Bar Info | TEXT | ro | - |
| other | `d25f` | Zoom Setting | MENU | ro | 3 choices |
| other | `d260` | Zoom Type Status | MENU | ro | - |
| other | `d261` | PTP Property 0xd261 | RANGE | ro | 0..4.29497e+09 step 1 |
| other | `d262` | Wireless Flash | MENU | rw | 2 choices |
| other | `d263` | Red Eye Reduction | MENU | ro | - |
| other | `d264` | Remote Control Restrict | MENU | ro | - |
| other | `d267` | Live View Area | RANGE | ro | 0..4.19435e+07 step 1 |
| other | `d268` | PC Save Image Size | MENU | ro | - |
| other | `d269` | PC Save Image Format | MENU | ro | - |
| other | `d26a` | Live View Image Quality | MENU | rw | 2 choices |
| other | `d26b` | CustomWB Capture Area | MENU | ro | 1 choices |
| other | `d26c` | CustomWB Capture Frame Size | MENU | ro | 1 choices |
| other | `d26d` | CustomWB Capture Standby Enable | MENU | ro | 2 choices |
| other | `d26e` | CustomWB Capture Standby Cancel Enable | MENU | ro | 2 choices |
| other | `d26f` | CustomWB Capture Enable | MENU | ro | 2 choices |
| other | `d270` | CustomWB Execution State | MENU | ro | - |
| other | `d271` | Settings Save Enable | MENU | ro | 2 choices |
| other | `d272` | Settings Read Enable | MENU | ro | 2 choices |
| other | `d273` | Settings Save/Read State | MENU | ro | - |
| other | `d274` | FTP Setting Save Enable | MENU | ro | 2 choices |
| other | `d275` | FTP Setting Read Enable | MENU | ro | 2 choices |
| other | `d276` | FTP Setting Save Read State | MENU | ro | - |
| other | `d278` | PTP Property 0xd278 | TEXT | ro | - |
| other | `d27c` | PTP Property 0xd27c | MENU | ro | - |
| other | `d27d` | PTP Property 0xd27d | MENU | ro | - |
| other | `d27e` | PTP Property 0xd27e | MENU | ro | - |
| other | `d27f` | PTP Property 0xd27f | MENU | ro | - |
| other | `d280` | PTP Property 0xd280 | MENU | ro | - |
| other | `d283` | PTP Property 0xd283 | MENU | ro | 2 choices |
| other | `d284` | PTP Property 0xd284 | MENU | ro | 2 choices |
| other | `d285` | PTP Property 0xd285 | MENU | ro | 2 choices |
| other | `d295` | PTP Property 0xd295 | MENU | ro | 2 choices |
| other | `d296` | PTP Property 0xd296 | MENU | ro | 2 choices |
| other | `d2c1` | ShutterHalfRelease | MENU | rw | - |
| other | `d2c2` | ShutterRelease | MENU | rw | - |
| other | `d2c3` | AELButton | MENU | rw | - |
| other | `d2c7` | RequestOneShooting | MENU | rw | - |
| other | `d2c8` | MovieRecButtonHold | MENU | rw | - |
| other | `d2c9` | FELButton | MENU | rw | - |
| other | `d2d1` | Manual Focus Adjust | RANGE | rw | 0..0 step 0 |
| other | `d2d9` | AWBLButton | MENU | rw | - |
| other | `d2dc` | AF Area Position | RANGE | rw | 0..0 step 0 |
| other | `d2dd` | Zoom Operation | RANGE | rw | 0..0 step 0 |
| settings | `capturetarget` | Capture Target | RADIO | rw | 3 choices |
| status | `batterylevel` | Battery Level | TEXT | ro | - |
| status | `cameramodel` | Camera Model | TEXT | ro | - |
| status | `deviceversion` | Device Version | TEXT | ro | - |
| status | `focusindication` | Focus Indication | RADIO | ro | 8 choices |
| status | `manufacturer` | Camera Manufacturer | TEXT | ro | - |
| status | `serialnumber` | Serial Number | TEXT | ro | - |
| status | `vendorextension` | Vendor Extension | TEXT | ro | - |