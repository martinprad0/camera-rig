#!/usr/bin/env python3
"""Latency battery for PTP/IP, mirroring what tools/bench/ measured over USB.

Every measurement separates two numbers that differ by orders of magnitude:

    accept_ms   the camera acknowledges the request
    settle_ms   the camera reports the new state, or the state actually changes

Over USB those differed by roughly 100x. They differ here too, and conflating
them is the single easiest way to publish a wrong latency figure.

Safety: originals are read before anything is written and restored at the end.
0xd2dd is momentary and is always returned to 0. Nothing here formats media
(0xd2ca is never touched) and no property outside SAFE_PROPS is written.
"""

import itertools
import json
import sys
import time

sys.path.insert(0, __import__("os").path.dirname(__file__))
from client import (OP_CLOSE_SESSION, OP_OPEN_SESSION, connect_command,
                    connect_event, identity, operation, sony_handshake)
from control import RC_OK, read_props, write

# Reversible, inert properties used purely for write-latency timing.
SAFE_PROPS = {
    0x5005: ("White Balance", 0x0004),
    0x5004: ("Image Size", 0x0002),
}
CTRL_AF = 0xd2c1        # shutter button half press
CTRL_SHUTTER = 0xd2c2   # shutter button full press
CTRL_MOVIE = 0xd2c8     # movie record button
CTRL_ZOOM = 0xd2dd      # momentary: -1 wide, 0 stop, +1 tele

WATCH_FOCUS = 0xd213
WATCH_SHOTS = 0xd249
WATCH_MOVIE = 0xd21d
WATCH_BAR = 0xd25d


def poll_until(sock, counter, code, want_change_from, timeout=8.0):
    """Poll one property until it differs from a starting value."""
    t0 = time.perf_counter()
    last = want_change_from
    while (time.perf_counter() - t0) < timeout:
        props = read_props(sock, operation, counter)
        d = props.get(code)
        if d is not None:
            last = d["value"]
            if last != want_change_from:
                return (time.perf_counter() - t0) * 1000, last
    return None, last


def main():
    ip = sys.argv[1] if len(sys.argv) > 1 else "192.168.122.1"
    counter = itertools.count(1)
    guid, name, _ = identity()
    sock, conn = connect_command(ip, guid, name, 25.0)
    evt = connect_event(ip, conn, 25.0)
    results = {"ip": ip, "when": time.strftime("%Y-%m-%dT%H:%M:%S"), "tests": []}

    def record(**kw):
        results["tests"].append(kw)
        return kw

    try:
        operation(sock, OP_OPEN_SESSION, params=(1,), txn=0)
        sony_handshake(sock, counter)
        base = read_props(sock, operation, counter)
        originals = {c: base[c]["value"] for c in SAFE_PROPS if c in base}
        print(f"originals: " + ", ".join(f"0x{c:04x}={v}" for c, v in originals.items()))

        # ---- 1. property writes via 0x9205 -------------------------------
        print("\n=== property write (SDIOSetExtDevicePropValue 0x9205) ===")
        for code, (label, dtype) in SAFE_PROPS.items():
            d = base.get(code)
            if not d or not d.get("choices"):
                continue
            target = next((c for c in d["choices"] if c != d["value"]), None)
            if target is None:
                continue
            rc, accept = write(sock, operation, counter, code, target, dtype)
            ms, now = poll_until(sock, counter, code, d["value"])
            r = record(test="prop_write", code=f"0x{code:04x}", label=label,
                       frm=d["value"], to=target, rc=f"0x{rc:04x}",
                       accept_ms=accept, settle_ms=ms, observed=now)
            print(f"  {label:<14} {d['value']} -> {target}  rc {rc:#06x}  "
                  f"accept {accept:6.1f} ms   settle "
                  f"{('%.1f ms' % ms) if ms else 'TIMEOUT'}")

        # ---- 2. autofocus via 0x9207 -------------------------------------
        print("\n=== autofocus (0xd2c1 half press) ===")
        f0 = read_props(sock, operation, counter).get(WATCH_FOCUS, {}).get("value")
        rc, accept = write(sock, operation, counter, CTRL_AF, 2, 0x0004, control=True)
        ms, now = poll_until(sock, counter, WATCH_FOCUS, f0, timeout=6.0)
        print(f"  half press rc {rc:#06x}  accept {accept:.1f} ms   "
              f"focus {f0} -> {now} in {('%.1f ms' % ms) if ms else 'no change'}")
        record(test="af", rc=f"0x{rc:04x}", accept_ms=accept, settle_ms=ms,
               focus_from=f0, focus_to=now)
        write(sock, operation, counter, CTRL_AF, 1, 0x0004, control=True)

        # ---- 3. zoom via 0x9207 ------------------------------------------
        print("\n=== zoom (0xd2dd, momentary) ===")
        for direction, hold in ((+1, 1.5), (-1, 1.5)):
            b0 = read_props(sock, operation, counter).get(WATCH_BAR, {}).get("value")
            rc, accept = write(sock, operation, counter, CTRL_ZOOM, direction,
                               0x0001, control=True)
            onset, seen = poll_until(sock, counter, WATCH_BAR, b0, timeout=hold + 2)
            time.sleep(hold)
            srac, stop_ms = write(sock, operation, counter, CTRL_ZOOM, 0, 0x0001,
                                  control=True)
            time.sleep(1.5)
            b1 = read_props(sock, operation, counter).get(WATCH_BAR, {}).get("value")
            print(f"  {'TELE' if direction > 0 else 'WIDE'}  accept {accept:6.1f} ms  "
                  f"stop {stop_ms:6.1f} ms   bar {b0} -> {b1}  "
                  f"(delta {b1 - b0:+d})  first movement seen at "
                  f"{('%.1f ms' % onset) if onset else 'not seen'}")
            record(test="zoom", direction=direction, hold_s=hold,
                   rc=f"0x{rc:04x}", accept_ms=accept, stop_ms=stop_ms,
                   onset_ms=onset, bar_from=b0, bar_to=b1, delta=b1 - b0)

        # ---- 4. shutter via 0x9207 ---------------------------------------
        print("\n=== shutter (0xd2c2 full press) ===")
        s0 = read_props(sock, operation, counter).get(WATCH_SHOTS, {}).get("value")
        rc, accept = write(sock, operation, counter, CTRL_SHUTTER, 2, 0x0004,
                           control=True)
        ms, now = poll_until(sock, counter, WATCH_SHOTS, s0, timeout=8.0)
        write(sock, operation, counter, CTRL_SHUTTER, 1, 0x0004, control=True)
        print(f"  rc {rc:#06x}  accept {accept:.1f} ms   shots {s0} -> {now}  "
              f"in {('%.1f ms' % ms) if ms else 'no change'}")
        record(test="shutter", rc=f"0x{rc:04x}", accept_ms=accept, settle_ms=ms,
               shots_from=s0, shots_to=now)

        # ---- 5. movie via 0x9207 -----------------------------------------
        print("\n=== movie record (0xd2c8), ~2 s ===")
        m0 = read_props(sock, operation, counter).get(WATCH_MOVIE, {}).get("value")
        rc, accept = write(sock, operation, counter, CTRL_MOVIE, 2, 0x0004,
                           control=True)
        ms, now = poll_until(sock, counter, WATCH_MOVIE, m0, timeout=8.0)
        print(f"  start rc {rc:#06x}  accept {accept:.1f} ms   state {m0} -> {now}  "
              f"rolling at {('%.1f ms' % ms) if ms else 'no change'}")
        time.sleep(2.0)
        rc2, accept2 = write(sock, operation, counter, CTRL_MOVIE, 1, 0x0004,
                             control=True)
        ms2, now2 = poll_until(sock, counter, WATCH_MOVIE, now, timeout=8.0)
        print(f"  stop  rc {rc2:#06x}  accept {accept2:.1f} ms   state {now} -> {now2}  "
              f"stopped at {('%.1f ms' % ms2) if ms2 else 'no change'}")
        record(test="movie", start_rc=f"0x{rc:04x}", start_accept_ms=accept,
               rolling_ms=ms, stop_rc=f"0x{rc2:04x}", stop_accept_ms=accept2,
               stopped_ms=ms2)

        # ---- restore ------------------------------------------------------
        print("\n=== restoring ===")
        for code, value in originals.items():
            rc, _ = write(sock, operation, counter, code, value,
                          SAFE_PROPS[code][1])
            time.sleep(0.5)
            now = read_props(sock, operation, counter).get(code, {}).get("value")
            ok = "ok" if now == value else f"MISMATCH now={now}"
            print(f"  0x{code:04x} -> {value}  rc {rc:#06x}  {ok}")
        write(sock, operation, counter, CTRL_ZOOM, 0, 0x0001, control=True)
        operation(sock, OP_CLOSE_SESSION, txn=next(counter))
    finally:
        try:
            write(sock, operation, counter, CTRL_ZOOM, 0, 0x0001, control=True)
        except Exception:
            pass
        evt.close()
        sock.close()

    out = f"results/ptpip-bench-direct-{time.strftime('%Y%m%d-%H%M%S')}.json"
    with open(out, "w") as fh:
        json.dump(results, fh, indent=2, default=str)
    print(f"\nwritten {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
