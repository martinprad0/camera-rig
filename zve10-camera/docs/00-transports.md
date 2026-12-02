# The four transports, and what each can carry

Everything here is either from Sony's own documentation (cited) or marked as
something we still have to measure. The point of the project is to replace the
"to measure" rows with numbers.

## A — USB, `USB Connection = PC Remote`

The camera exposes PTP with Sony's proprietary vendor extension. This is the
control channel: set and read exposure properties, trip the shutter, pull the
resulting still, and receive a liveview preview stream.

Documented: PC Remote Function supports **USB, Wi-Fi Direct and Wi-Fi Access
Point** as connection methods, and has sub-settings for
`Still Img. Save Dest.` (PC Only / PC+Camera / Camera Only), `RAW+J PC Save Img`
(RAW & JPEG / JPEG Only / RAW Only) and `PC Save Image Size` (original or a
2M-equivalent JPEG). Sony's own client is Imaging Edge Desktop (Remote), which
has no Linux build.

The documentation is written entirely around **still** shooting, which led me
to record here that movie recording was not available over PC Remote. Probing
the body disproved it: `/main/actions/movie` is a writable toggle, backed by
`MovieRecButtonHold` (0xd2c8), with `Movie Recording State` (0xd21d) readable
and movie format and quality settable via 0xd241/0xd242. The PTP surface is
wider than the Help Guide describes — roughly 110 properties, about 60 of them
Sony vendor codes. Read the documentation as a floor, not a ceiling.

Our client is `gphoto2` / `python-gphoto2`, and it works off the shelf:
capabilities report **Sony Capture** with capture choices Image, Preview and
Trigger Capture. The "does not support generic capture" error that circulates
for this body refers to *generic* capture only, which is indeed absent.

Two caveats to carry into every result: the widely-cited bug report of *"your camera does not support generic
capture"* on a ZV-E10 was against libgphoto2 **2.5.28**, and this host has
**2.5.33** — so it is not evidence about our setup. And the `gphoto2` CLI that
Fedora 43 ships is itself 2.5.28, older than the library; camera support lives
in the library, so this should not matter, but note the pair of versions.

Measured 2026-09-20: liveview 1024×680 at 26 fps / 8.53 Mbit/s, instruction
floor ~2 ms median on the wire. The bottleneck is the body, not USB 2.0 —
liveview uses under 2% of the bus. Still to measure: shutter latency, full-res
still transfer time, and property-write latency. Details in
`docs/02-findings.md`.

## B — USB, `USB Streaming` (UVC/UAC)

The camera becomes a standard USB Video Class device; no driver, no capture
card, and `/dev/video*` picks it up via the already-loaded `uvcvideo`.

Documented ceiling, and it is a low one: **1280×720 at 30 or 25 fps**, audio
PCM 48 kHz 16-bit stereo. No 4K, no 1080p.

Documented exclusions while streaming is active — you cannot record the
stream to the card, cannot operate the menus, cannot enter playback, cannot
capture a custom white balance, and cannot use **PC Remote Function** or
**Smartphone Connect**. `Power Save Start Time` is disabled and the body draws
power from the host.

So B gives video and takes away all control. A gives control and no movie
feed. **There is no USB configuration that provides both** — confirming this is
test one, and it is the central limit of this camera.

To measure: what `v4l2-ctl --list-formats-ext` really reports versus the
manual; actual achieved fps and latency; whether the stream survives being fed
through the loaded `v4l2loopback`.

## C — Wi-Fi, PC Remote over Wi-Fi Direct or Access Point

Same PTP command set as A, carried over PTP/IP. This is the interesting one,
because it is how **Monitor+** on the iPhone talks to a ZV-E10 — and Monitor+
manages liveview plus exposure control that way, on a body Sony's official SDK
does not cover.

There is no Linux client for this. Sony describes its remote control as a
proprietary extension of ISO PTP, and the reverse-engineering that exists is
scattered: `alpha-fairy` documents a PTP dialect obtained by watching Imaging
Edge Remote in Wireshark, and lists the ZV-E10 as theoretically working but
untested.

The radio is 2.4 GHz only on this body, which sets the real bandwidth ceiling
regardless of protocol. The host has `wlo1` plus a `p2p-dev-wlo1` interface,
so Wi-Fi Direct is at least possible from this end.

Measured 2026-09-20, Access Point mode: **it works from Linux**, but not with
libgphoto2 — its abilities list has no Sony PTP/IP entry, so we wrote our own
client in `tools/ptpip/`. Pairing is keyed to a stable initiator GUID and the
camera withholds its handshake reply until a human approves on the body, which
is the whole reason gphoto2 reports a timeout.

Liveview is **1024x680, identical to USB**, at **1.31 fps / 0.39 Mbit/s**. That
is 4% of the USB frame rate, and it measures the radio environment rather than
the camera: ICMP to the body shows 79.9 ms average RTT and 13% loss at 1400
bytes, with 20 APs sharing 2.4 GHz. Meanwhile the control channel is *faster*
than USB — a full property tree read takes 155 ms against 430-570 ms. Small
payloads are fine; 36 KiB frames are not.

Image transfer is still refused: `GetStorageIDs` returns `0x2013`
StoreNotAvailable, matching transport A from a different direction.

The operation list does advertise **`0x9207` SDIOControlDevice**, with `0xd2dd`
Zoom Operation among the control codes — the suspected real power-zoom path
that libgphoto2 never exposes.

Still to measure: Wi-Fi Direct, which removes the router hop and lets the
camera choose its own channel; whether `Still Img. Save Dest.` unlocks storage;
and `0x9207` for kit-lens zoom.

The productive shortcut is to put a phone running Monitor+ on the same
network and watch the exchange with `tshark`. That turns a blind
reverse-engineering problem into transcription.

## D — micro-HDMI into a capture card

The only path to a full-resolution, low-latency feed while the camera still
has its own controls. Needs hardware we do not have, so it is out of scope
until a card exists — but it is the honest answer if the conclusion of A–C is
that 720p is the ceiling for anything cable-based.

## The combination worth chasing

**B for video, C for control**: the UVC feed over the cable at 720p30, with
commands going over Wi-Fi so they do not need the USB interface that streaming
has monopolised. Sony documents that USB Streaming disables PC Remote *and*
Smartphone Connect, which suggests the body shuts down its wireless remote
stack in streaming mode too — but the wording concerns those named features,
not the radio itself, so it is worth testing rather than assuming. If it
works, it is the closest a ZV-E10 gets to what Monitor+ does while also
feeding a computer.

## Sources

- [Camera Remote SDK — supported models](https://support.d-imaging.sony.co.jp/app/sdk/en/index.html) (ZV-E10 absent; ZV-E10M2 present)
- [ZV-E10 Help Guide — PC Remote Function](https://helpguide.sony.net/ilc/2070/v1/en/contents/TP0002392805.html)
- [ZV-E10 Help Guide — USB Streaming](https://helpguide.sony.net/ilc/2070/v1/en/contents/TP1000201566.html)
- [ZV-E10 Help Guide — USB Connection](https://helpguide.sony.net/ilc/2070/v1/en/contents/TP0001117083.html)
- [Sony — remote control via a proprietary extension of ISO PTP](https://www.sony.co.uk/presscentre/sony-enables-remote-control-of-a-wide-camera-range-through-iso-ptp-protocol-through-proprietary-extension)
- [Monitor+ — App Store listing, ZV-E10 in the Wi-Fi model list](https://apps.apple.com/us/app/monitor/id1554619768)
- [alpha-fairy — reverse-engineered Sony Wi-Fi PTP](https://github.com/frank26080115/alpha-fairy)
- [gphoto2 issue #617 — ZV-E10 generic capture, on 2.5.28](https://github.com/gphoto/gphoto2/issues/617)
