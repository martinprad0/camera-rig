# Sony Testing

Finding the real limits of image and command transmission between this PC
(Fedora Silverblue 44) and a **Sony ZV-E10** — the original body, not the
ZV-E10 II. That distinction decides almost everything below.

## The headline constraint

**Sony's official Camera Remote SDK does not support the original ZV-E10.**
The supported list is ILX-LR1, ILCE-1M2, ILCE-1, ILCE-9M3, ILCE-9M2,
ILCE-7RM6, ILCE-7RM5, ILCE-7RM4A, ILCE-7RM4, ILCE-7CR, ILCE-7SM3, ILCE-7M5,
ILCE-7M4, ILCE-7CM2, ILCE-7C, ILCE-6700 — plus **ZV-E10M2** (the II). The
original is absent, so the clean, documented, Linux-supported C++ route is
closed to us. Everything we do is either a generic-PTP client or a
reverse-engineered one.

Monitor+ on the iPhone does support the ZV-E10 over Wi-Fi. It does not use
the SDK either: Sony's remote control is a proprietary vendor extension of
ISO PTP, and apps like Monitor+ speak that extension over PTP/IP directly.
Reproducing Monitor+ therefore means speaking that dialect ourselves.

## Four transports, four different ceilings

| # | Transport | Carries | Known ceiling | Status |
|---|-----------|---------|---------------|--------|
| A | USB, `USB Connection = PC Remote` | PTP commands, stills, liveview, **movie record and optical zoom** | liveview 9.24 Mbit/s — camera-limited, not bus-limited; ~2 ms per instruction | **measured** |
| B | USB, `USB Streaming` (UVC/UAC) | video + audio, no control at all | **1280×720, 30/25 fps, hard stop** | to measure |
| C | Wi-Fi, PC Remote over Wi-Fi Direct or Access Point | PTP/IP: full command set incl. **optical zoom**, liveview, **no image transfer** | liveview 5.75 fps (Direct); reads **5-6x faster** than USB, writes 50-200x slower | **measured** |
| D | micro-HDMI into a capture card | video only | whatever the card does | no hardware yet |

Transport A turned out wider than Sony documents it: the PTP surface includes
movie recording, focus stepping and zoom, not just stills. See
`docs/02-findings.md`.

A and B are **mutually exclusive**. Sony documents that while USB Streaming
is live you cannot use PC Remote Function, cannot use Smartphone Connect,
cannot record to the card, and cannot even open the menus. So there is no USB
configuration that gives full-resolution video *and* command control at the
same time. That is the single most important limit of this camera, and
confirming it is test one.

The interesting combination is therefore **B for video + C for control**:
UVC over the cable, commands over the air. Whether the body tolerates that
pairing is an open question and the thing this project most wants to answer.

## Layout

    docs/00-transports.md          what each path can carry, with sources
    docs/01-install.md             what to install, and where
    docs/02-findings.md            open questions and the results log, 14 sessions
    docs/03-measurement.md         how each number is taken, so runs stay comparable
    docs/04-packages-and-camera.md every package's option surface mapped to what it
                                   actually makes this body do, the four behaviours
                                   that will mislead you, and the 141-node table
    docs/05-drivers.md             **read this first if you are picking the project
                                   up cold.** The four software paths to the camera,
                                   which library can express what, who claims the
                                   USB device, the protocol details you cannot guess,
                                   and the reproducible crashes
    env/setup.sh                   installs into the existing `python` toolbox
    results/                       raw JSON / JSON-lines samples, one file per run

### Tools

Read-only, safe to run first:

    tools/probe_connections.py  which of the six PC connections is active, and why the
                                others are not. `--skip-wifi` for a fast USB-only pass
    tools/probe-usb.sh          first contact: what the body admits to over PTP
    tools/inventory.py          dump the whole property tree to results/
    tools/watch_lens.py         print focalposition/zoom as the lens is worked by hand

Control:

    tools/backends.py           one SonyPtp class; USB and Wi-Fi subclass it. The camera
                                side of the gamepad remote

The **gamepad remote itself no longer lives in this project.** The PS2 pad is shared
hardware, so its code moved to `../remotes/` (`sony/run.sh`, `sony/camera_remote.py`,
`sony/learn.py`, `sony/rawlog.py`), which imports `tools/backends.py` from here. This project
stays self-contained: it knows nothing about the pad, and nothing here imports from that folder.

Wireless (PTP/IP, port 15740):

    tools/ptpip/client.py       the PTP/IP client. Persistent GUID in results/
    tools/ptpip/wait_pair.py    unattended pairing; waits patiently for your press
    tools/ptpip/props.py        decode SDIOGetAllExtDevicePropInfo
    tools/ptpip/control.py      the 0x9205 property / 0x9207 control split
    tools/ptpip/measure.py      transport measurement battery
    tools/ptpip/bench_direct.py recording-mode latency battery
    tools/ptpip/probe_init.py   init-variant prober. **Costs a pairing approval**
    tools/wifi_direct.sh        join the camera, measure, restore the home network
    tools/wifi_hold.sh          join the camera and stay joined

USB, below libgphoto2:

    tools/usbptp/usbptp.py      raw PTP on the bulk endpoints. The only path to
                                SDIOControlDevice over the cable, so the only way
                                to drive zoom over USB

Benches (one per question, all writing to results/):

    tools/bench/ptp_bench.py        instruction latency
    tools/bench/settings_bench.py   property write latency
    tools/bench/settle_bench.py     acceptance versus effect
    tools/bench/sweep.py            every writable node, one value each
    tools/bench/conditional.py      which nodes unlock which others
    tools/bench/capture_bench.py    still, burst, bracket, movie, download
    tools/bench/liveview_quality.py liveview at each quality setting
    tools/bench/shootmode_bench.py  Photo / Video / S&Q switching
    tools/bench/zoom_probe.py       every zoom node, every state
    tools/bench/zoom_optical.py     optical zoom on the kit lens
    tools/bench/raw_ptp.py          raw PTP without the Sony handshake

Restore, after any session that writes:

    tools/restore_golden.py     put the body back to the owner's settings.
                                `--check` verifies without writing
    tools/restore_run.py        undo one bench run from its .originals.json

## Start here

    cd ~/opt/python3.11/hardware/zve10-camera
    ./env/setup.sh                # once
    ./tools/probe-usb.sh          # camera on, USB Connection = PC Remote

## Sources

- [Camera Remote SDK — supported models](https://support.d-imaging.sony.co.jp/app/sdk/en/index.html)
- [ZV-E10 Help Guide — PC Remote Function](https://helpguide.sony.net/ilc/2070/v1/en/contents/TP0002392805.html)
- [ZV-E10 Help Guide — USB Streaming](https://helpguide.sony.net/ilc/2070/v1/en/contents/TP1000201566.html)
- [Sony: remote control via proprietary extension of ISO PTP](https://www.sony.co.uk/presscentre/sony-enables-remote-control-of-a-wide-camera-range-through-iso-ptp-protocol-through-proprietary-extension)
- [Monitor+ on the App Store](https://apps.apple.com/us/app/monitor/id1554619768)
- [alpha-fairy — reverse-engineered Sony Wi-Fi PTP notes](https://github.com/frank26080115/alpha-fairy)
