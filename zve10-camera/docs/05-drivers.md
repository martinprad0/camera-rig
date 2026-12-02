# The driver stack, end to end

Written to be read cold, with no memory of the sessions that produced it. If you
are picking this project up again and remember nothing, read this file and
`docs/02-findings.md`'s opening table, in that order.

Everything here was verified on 2026-09-21 on this machine, not recalled.

---

## 1. There are four separate software paths to this camera, not one

This is the single most important thing to understand, and the thing that cost
this project the most time. "Does the camera support X?" is almost never the
right question. The right question is **"which of the four paths did I ask, and
can that path express X?"**

| # | Path | Library | Transport | Reaches | Does not reach |
|---|---|---|---|---|---|
| 1 | `python-gphoto2` | its **own bundled** libgphoto2 2.5.34 | USB | the full 141-node property tree, stills, liveview, movie record | anything that is not a *property* — so not zoom, not relative aperture |
| 2 | `gphoto2` CLI | Fedora's libgphoto2 **2.5.33** | USB | same protocol, **smaller visible tree** | as above, plus it hides nodes path 1 shows |
| 3 | `tools/usbptp/usbptp.py` | `pyusb` → libusb 1.0.30 | USB bulk endpoints | **everything**, including `SDIOControlDevice` | nothing known |
| 4 | `tools/ptpip/client.py` | plain `socket`, no library | Wi-Fi, TCP 15740 | **everything** | image transfer (camera refuses, `0x2013`) |

Paths 1 and 2 are the same protocol as 3 and 4. **PTP is PTP.** The difference is
purely what the library in front of it is willing to send.

### Why paths 1 and 2 cannot drive zoom or step aperture

libgphoto2 models every Sony vendor code as a property and writes it with
`SetDevicePropValue`. Sony has **two** write opcodes:

    0x9205  SDIOSetExtDevicePropValue   properties  (65 codes on this body)
    0x9207  SDIOControlDevice           controls    (16 codes on this body)

Two of the things you most want are controls, not properties:

    0xd2dd  Zoom Operation    momentary motor: -1 wide, 0 stop, +1 tele
    0x5007  Aperture          relative step: 1 stops down, 0xFFFF opens up

libgphoto2 has no API for `0x9207`. It accepts your write, reports success, and
the lens does not move. This produced six sessions of wrong conclusions. See
Session 14 in the findings.

**Corollary, and a rule for this project: never conclude a control is
unavailable from a read of the config tree. Attempt the write.** A `getset` of 0
in the property descriptor means "this is not a property" — it does **not** mean
"not settable". That mistake was made three times here, on zoom and twice on
aperture.

---

## 2. Two different libgphoto2 builds are installed, and they disagree

    host                  libgphoto2-2.5.33-2.fc44   (rpm, Silverblue base image)
    python toolbox, dnf   libgphoto2-2.5.33-1.fc43   (what the `gphoto2` CLI uses)
    python toolbox, pip   libgphoto2 2.5.34          (BUNDLED inside the wheel)

The `python-gphoto2` 2.6.4 wheel ships its own `libgphoto2.so.6`, its own
`libgphoto2_port.so.12` and its own 21 camlibs, here:

    ~/.local/lib/python3.11/site-packages/gphoto2/libgphoto2/
    ~/.local/lib/python3.11/site-packages/gphoto2/libgphoto2/camlibs/ptp2.so

It does **not** use the system library at all. So `gphoto2 --version` tells you
nothing about what your Python script is talking to. Ask Python:

    python3.11 -c "import gphoto2; print(gphoto2.gp_library_version(0))"
    # -> ['2.5.34', 'standard camlibs', 'gcc', 'no ltdl', 'EXIF']

This is not academic. Session 4's finding *"the tree is bigger than we thought,
and the CLI was hiding it"* is this difference: 2.5.34 exposes nodes 2.5.33 does
not. **Trust the Python surface; treat the CLI as a convenience.**

---

## 3. libgphoto2 has no Sony PTP/IP entry, and that is why path 4 exists

Verified against the loaded abilities list, 2797 camera entries:

    entries reachable over PTP/IP (GP_PORT_PTPIP, bit 16):  6
        Canon EOS (WLAN), Fuji X (WLAN), Nikon 1 (WLAN),
        Nikon DSLR (WLAN), PTP/IP Camera, Ricoh Theta (WLAN)

    ZV-E10 entries:
        Sony ZV-E10 (Control)      port=4   <- GP_PORT_USB only
        Sony ZV-E10 (MTP mode)     port=4
        Sony ZV-E10M2 (MTP mode)   port=4

No Sony entry carries the PTP/IP bit. The generic `PTP/IP Camera` entry exists
but does not complete Sony's vendor handshake, and `gphoto2 --port ptpip:...`
fails with `read PTPIPHeader: Connection timed out` — **not** a protocol
mismatch, but the camera withholding its reply until a human approves the
pairing on the body, which libgphoto2's fixed short timeout never waits for.

That is the whole reason `tools/ptpip/client.py` is hand-written. There is no
library route to this camera over Wi-Fi on Linux.

---

## 4. Kernel side: who claims the camera, and how to take it back

### The USB device

    054c:0d97   Sony ZV-E10
    USB 2.0, one configuration, interface 0
    bInterfaceClass 6 (Imaging), 2 bulk endpoints @ 512 B + 1 interrupt @ 32 B
    bulk IN 0x81, bulk OUT 0x02

**The interface class IS the camera's menu setting.** This is the cheapest way
to know what mode the body is in, with no protocol talk at all:

    06  Imaging / PTP    -> USB Connection = PC Remote (or Mass Storage MTP)
    08  Mass Storage     -> USB Connection = Mass Storage
    0e  Video            -> USB Streaming (UVC)

Read it from sysfs; `tools/probe_connections.py` does exactly this and is the
right first command of any session.

### udev claims it generically, not by model

`/usr/lib/udev/rules.d/40-libgphoto2.rules` contains **no** `054c` entry. It
matches on the interface descriptor instead:

    ENV{ID_USB_INTERFACES}=="*:060101:*", ENV{ID_GPHOTO2}="1", ENV{GPHOTO2_DRIVER}="PTP"

So any still-image-class device is tagged, this body included. Which means:

### gvfs will race you for the camera

These are running permanently on this desktop:

    /usr/libexec/gvfs-gphoto2-volume-monitor
    /usr/libexec/gvfs-mtp-volume-monitor

When the camera appears in PTP mode the monitor may mount it, and a mounted
camera is a camera you cannot claim. Symptom: `Could not claim the USB device`
or an init that hangs. Fix, in order of preference:

    gio mount -l | grep -i gphoto          # is it actually mounted?
    gio mount -u gphoto2://<host>          # unmount just this one
    # last resort, and it comes back on next login:
    pkill -f gvfs-gphoto2-volume-monitor

`tools/probe_connections.py` checks the gvfs state for you and says so.

**Never use `pkill -f` with a pattern that appears in your own command line.**
`pkill -f gvfs` from a shell whose history or command contains "gvfs" kills the
shell (exit 144). This happened twice in this project.

### No kernel driver binds the PTP interface

`usb_storage` is loaded but binds only in Mass Storage mode; `uvcvideo` binds
only in USB Streaming mode. In PC Remote mode nothing kernel-side holds
interface 0, so `pyusb` can claim it directly. `usbptp.py` still calls
`detach_kernel_driver(0)` defensively and swallows the exception when there is
nothing attached.

### Only one client at a time

libusb and libgphoto2 both claim interface 0 exclusively. A gphoto2 session and
`usbptp.py` cannot coexist — close one before opening the other. Symptom is a
`Resource busy` on `claim_interface`, or a gphoto2 init failure.

### Wi-Fi: one station, and the camera is the AP

    rtw89_8852be  (Realtek RTL8852BE)

This chip allows **one `managed` interface**. In Wi-Fi Direct the camera *is*
the access point, so joining it means leaving the home network for the
duration — you cannot hold both. `tools/wifi_direct.sh` and `wifi_hold.sh`
restore the home network (`$HOME_SSID`) from an `EXIT` trap; keep that trap in anything new.

Camera as AP: it is the default gateway, `192.168.122.1` in Direct mode,
`192.168.2.36` when the camera joined the house network in Access Point mode.

### v4l2 lives in the toolbox, not on the host

`v4l2-ctl` is **not** installed on the host — `command not found` there. It is
in the `python` toolbox (`v4l-utils` 1.32.0). `v4l2loopback` and `uvcvideo` are
both loaded host-side. `/dev/video0..2` on this laptop are the built-in webcam
and the loopback, **not** the camera; match on the Sony vendor id in the sysfs
ancestry before believing a video node is the ZV-E10.

---

## 5. Protocol notes you cannot guess and will otherwise rediscover painfully

### PTP container framing

    uint32  length, including this header
    uint16  container type   1 command, 2 data, 3 response, 4 event
    uint16  code
    uint32  transaction id
    ...     up to five uint32 parameters, or the data payload

**The opcode is uint16, not uint32.** Packing it as 32 bits shifts the
transaction id and every parameter by two bytes, and the camera responds by
saying nothing at all rather than by erroring. This cost an evening. Over PTP/IP
the same body is wrapped in a phase word:

    struct.pack("<IHI", phase, opcode, txn)   # phase 1 no data, 2 with data

### Sony's mandatory handshake

Nothing vendor-specific answers until this completes, on either transport:

    OpenSession
    SDIOConnect(1)
    SDIOConnect(2)
    SDIOGetExtDeviceInfo(0xC8)
    SDIOConnect(3)

`tools/bench/raw_ptp.py` deliberately skips it, which is why that tool stalls on
vendor properties. That is intentional and documented, not a bug.

### The property-info dataset has an 8-byte header

`SDIOGetAllExtDevicePropInfo` (0x9209) returns:

    uint32 descriptor count
    uint32 second word, zero on this body     <- easy to miss
    then per descriptor:
      uint16 code, uint16 type, uint8 getset, uint8 is-enabled,
      default value, current value, uint8 form flag, form data

Starting the walk at offset 4 makes the first code read as `0x0000` and the
whole decode aborts on descriptor one. Start at 8. See `tools/ptpip/props.py`.

### PTP/IP pairing is keyed to the initiator GUID

The camera stores the 16-byte initiator GUID on approval and answers every other
GUID with `Init_Fail` reason 1. The GUID lives in
`results/ptpip-identity.json` and **no code path may generate a throwaway one** —
an early prober used `uuid.uuid4()`, the owner's approval landed on an identity
that could not be reproduced, and the pairing had to be redone by hand.

Wire states are distinguishable, which is what makes unattended pairing work:

| Wire behaviour | Meaning |
|---|---|
| silence, socket held open | approval dialog is on screen — **wait, do not disconnect** |
| `Init_Fail` reason 1, immediate | not in pairing state, or unknown GUID |
| immediate close | body busy with an earlier pending request |

Disconnecting cancels the dialog, so `wait_pair.py` uses a 3 s timeout to detect
an immediate rejection and a **180 s** patience window once the camera goes
quiet. Verified 2026-09-21: the pairing **survives the camera's Wi-Fi being
switched off and on, and survives SSID/channel rotation.** Only losing the
identity file costs an approval.

### Port 15740 is not open the instant you associate

It took ~6 s after association on the last check. Retry with backoff; a single
connect attempt will fail for no good reason.

---

## 6. Camera behaviours that look like driver bugs and are not

These four have cost more debugging time than every real bug combined.

1. **The first property write after connect is silently discarded.** Accepted,
   reported successful, no effect. True through libgphoto2 *and* through raw
   PTP, so it is the camera, not the library. **Burn a throwaway write** after
   connecting.
2. **Reads lag writes by 300–1000 ms.** A readback immediately after a write
   returns the old value. Do not treat that as failure.
3. **An invalid choice string is a silent no-op** through libgphoto2 — no error.
   `set_value("Standard")` on `imagequality`, whose real choices are `RAW`,
   `RAW+JPEG`, `JPEG`, did nothing and said nothing. Validate against the
   node's own choice list.
4. **Acceptance is not effect.** Two latencies about 100× apart: the camera
   acknowledges in ~10 ms and obeys in ~1 s, and movie record acknowledges in
   4 ms and rolls 3.8 s later.

And one more, learned late: **relative controls want pacing, not
acknowledgement.** Polling to confirm each zoom or aperture step starves the
next write and mis-detects limits. ~0.9 s between steps lands 5 of 5. Predict
the future state locally and let the worker catch up — see
`../remotes/sony/camera_remote.py` (moved out of this project; see the note under "The gamepad").

---

## 7. Do not touch these — libgphoto2 crashes, reproducibly

All of these are **segfaults in the library**, exit 139, taking your process
with them. All are worth reporting upstream and none has been.

| Trigger | Note |
|---|---|
| **writing** `0xd2dc` | hard crash |
| **writing** `0xd2d1` | hard crash |
| **reading** `0xd2dd` while `d25b` Zoom Enable Status is `1` | crashes only when zoom is enabled; reads fine when it is not. Write it blind, never read it |
| 8 back-to-back `get_config()` calls | do one tree read and cache it |
| sessions opened ~1.5 s apart | session churn. Space them, or batch into one session |
| `f-number` written mid-batch | died with 139 in a batch, succeeded alone seconds later. Same churn family |

Also on the do-not-touch list for a different reason:
`/main/actions/opcode` — arbitrary PTP opcode injection. It is the one node that
could reach functionality libgphoto2 does not implement, and the one with no
undo. Deliberately untested.

---

## 8. Reproducing the environment from nothing

Per this machine's standing policy: **the existing `python` toolbox, python3.11,
no new container and no venv.** See `docs/01-install.md`; `env/setup.sh` does it.

    ./env/setup.sh

    # dnf, into the toolbox's own /usr
    gphoto2 libgphoto2 libgphoto2-devel v4l-utils libusb1 wireshark-cli

    # pip --user, into ~/.local/lib/python3.11/site-packages
    gphoto2==2.6.4  pyusb==1.3.1  opencv-python-headless  pillow  numpy  evdev

Wrappers, not new ones:

    ~/bin/python/python3.11   ->  toolbox run -c python /usr/bin/python3.11
    ~/bin/python/pip3.11      ->  toolbox run -c python python3.11 -m pip

`~/.local/lib/python3.11` is safe to share with the host because the host has no
3.11 interpreter. `~/.local/lib/python3.14` is **not** — the host reads that one.

Verify the stack in one command:

    toolbox run -c python python3.11 -c "import gphoto2,usb; \
      print(gphoto2.__version__, gphoto2.gp_library_version(0)[0], usb.__version__)"
    # -> 2.6.4 2.5.34 1.3.1

`evdev` exposes no `__version__`; import it and check for `evdev.list_devices`.

### The gamepad

> **Moved.** The remote (`camera_remote.py`), its launcher (`run.sh`) and the learn tools now live in
> `../remotes/sony/`, outside this project, so the camera and gimbal projects stay isolated. The
> camera-side code it drives is `tools/backends.py` (previously `tools/gamepad/backends.py`). Older
> entries in `docs/02-findings.md` that mention `tools/gamepad/...` refer to these files at their old paths.

The adapter is `0810:0001`, which USB calls *Dual PSX Adaptor* and evdev calls
*Twin USB Joystick* — worth knowing, because a grep for one name will not find
the other. It exposes **two identical event devices**, one per socket, with
identical evdev names (currently `/dev/input/event11` and `event12`). The pad may be on either. Listen
on **all** matching nodes — `find_pads()` returns every match, and a
first-match-wins helper silently watches the empty port. `joydev` is loaded but
the code uses `evdev` directly.

---

## 9. First commands of a new session

    cd ~/opt/python3.11/hardware/zve10-camera

    # what is the camera actually doing, and what is holding it
    toolbox run -c python python3.11 tools/probe_connections.py --skip-wifi

    # did the last session leave the body as the owner likes it
    toolbox run -c python python3.11 tools/restore_golden.py --check

The owner's settings, which every session must restore before finishing:
**ISO 2000, shutter 1/250, f/3.5, mode M, Manual focus, RAW, Continuous Bracket
2.0 EV 3 Img.** Restore from a separate process, never from a `finally` block —
libgphoto2 crashes during restore often enough that a `finally` swallows it.

Firmware is **2.01**; Sony's current is 2.03. Every number in
`docs/02-findings.md` is against 2.01 and must be retaken after updating.
