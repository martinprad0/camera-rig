# Measurement method

The things worth measuring — instruction latency, USB bandwidth, wireless
bandwidth, liveview throughput — are all easy to measure badly. This is the
agreed method, so numbers taken weeks apart stay comparable.

## Rules for every run

Record, in the result file, without exception: camera firmware, `libgphoto2`
version, `gphoto2` CLI version, kernel, transport (A/B/C), cable or radio
details, battery vs USB power, and ambient light if the exposure could change
what the camera does. A number without these is not a result.

Report **distributions, not averages**. Latency on a camera bus is long-tailed;
a mean hides exactly the stalls we care about. Every latency figure is
reported as n, min, median, p95, max.

Discard the first few iterations of any run. The first PTP exchange after
connect includes session setup, and the first liveview frame includes sensor
and pipeline spin-up. They are real costs but they are a different measurement.

One variable at a time. Do not change transport and payload size in the same run.

## Instruction latency (transports A and C)

What we want is the round trip from "host issues a command" to "camera
acknowledges", separated from the time the camera then takes to act.

Three distinct quantities, and they must not be conflated:

1. **Property read** — `GetDevicePropValue` round trip. The cheapest possible
   exchange, so this is the floor of the control channel.
2. **Property write** — set ISO or shutter speed and time until the camera
   reports the new value back. Includes the camera actually applying it.
3. **Shutter latency** — release to "image ready", then separately release to
   "file fully on disk". These are different numbers and the second one is
   mostly transfer, not latency.

Method: loop a single operation several hundred times over one open session,
timing each with `time.perf_counter_ns()`. Never open a new session per
iteration — connection setup would dominate and tell us nothing.

Compare A against C directly, same operations, same count. The interesting
figure is not either one alone but the penalty the radio adds, because that is
what decides whether the B-plus-C combination is usable.

## USB bandwidth (transports A and B)

The body is USB 2.0, so 480 Mbit/s is the theoretical ceiling and ~35 MB/s is
a realistic one. The question is how much of that the camera can actually use,
and whether the limit is the bus or the camera's own processing.

- **Transport A, stills**: time full-resolution transfers with
  `Still Img. Save Dest. = PC Only`, and compare against the `PC Save Image
  Size` 2M option. If the 2M option is not roughly proportionally faster, the
  bottleneck is the camera, not the bus.
- **Transport A, liveview**: measure delivered frames/second and bytes/second
  over a sustained minute. Compare against the still-transfer rate — if
  liveview is far below what stills achieve, the limit is the camera's encoder.
- **Transport B, UVC**: 1280×720 at 30 fps is the documented ceiling. Confirm
  what `v4l2-ctl --list-formats-ext` really reports, then measure delivered fps
  and dropped frames over several minutes. Sustained, not burst — thermal
  behaviour matters on a body this small.

Separate the bus from the pipeline: run the transfer while nothing else is on
that USB root hub, and check `lsusb -t` to see what else shares it.

## Wireless bandwidth (transport C)

The body is 2.4 GHz only, which is the hard constraint and also the noisiest
band. Anything measured here is meaningless without noting the RF environment.

Record for every run: mode (Wi-Fi Direct vs Access Point), the channel, RSSI
from `iw dev wlo1 link`, and a scan of competing networks on that channel. In a
flat with a dozen 2.4 GHz networks, half the variance is the neighbours.

Measure liveview frames/second and bytes/second at a fixed distance, then
repeat at a few distances and through a wall. What we want is the shape of the
degradation, not a single best-case number.

Compare against what Monitor+ achieves on the same camera, same room, same
moment — that is the only fair yardstick for whether our client is leaving
performance on the table or hitting the camera's real ceiling.

## Output format

One JSON-lines file per run in `results/`, one object per iteration, plus a
header object carrying the environment. That keeps raw samples intact so the
distribution can be recomputed later without rerunning against the camera.
Summaries go in `docs/02-findings.md`; raw data never does.

Bench scripts live in `tools/bench/`.
