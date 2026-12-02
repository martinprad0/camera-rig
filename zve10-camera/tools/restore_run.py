#!/usr/bin/env python3.11
"""Restore the camera to the `originals` recorded in a settings-*.jsonl run.

Exists because libgphoto2's Sony driver segfaults often enough that an in-process
`finally` block is not a reliable place to restore state -- twice now a run has
died mid-restore and left settings changed. This drives ONE property per child
process, so a crash costs one property instead of the whole restore, and applies
them in dependency order (program mode first, then the exposure triple).

    toolbox run -c python python3.11 tools/restore_run.py            # latest run
    toolbox run -c python python3.11 tools/restore_run.py <file>
"""

import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "results"
ORDER_FIRST = ["expprogram", "f-number", "shutterspeed", "iso"]

CHILD = r'''
import sys, time, gphoto2 as gp
name, val = sys.argv[1], sys.argv[2]
c = gp.Camera(); c.init()
try:
    for _ in range(3):
        try:
            w = gp.gp_camera_get_single_config(c, name)[1]
            t = w.get_type()
            w.set_value(float(val) if t == gp.GP_WIDGET_RANGE else
                        int(float(val)) if t == gp.GP_WIDGET_TOGGLE else str(val))
            gp.gp_camera_set_single_config(c, name, w)
            # A written value is not visible for 300-1000 ms (see
            # tools/bench/settle_bench.py), so verifying after a fixed short
            # sleep reports false mismatches. Poll instead.
            deadline = time.time() + 3.0
            now = None
            while time.time() < deadline:
                c.wait_for_event(100)
                now = str(gp.gp_camera_get_single_config(c, name)[1].get_value())
                if now == str(val):
                    break
            if now == str(val):
                print("ok"); break
            print(f"mismatch now={now!r}")
        except gp.GPhoto2Error as e:
            print(f"error {e}")
        time.sleep(0.5)
finally:
    try: c.exit()
    except Exception: pass
'''


def main():
    if len(sys.argv) > 1:
        path = Path(sys.argv[1])
        if not path.exists():            # a bare filename means results/
            path = RESULTS / path.name
    else:
        path = max((*RESULTS.glob("settings-*.jsonl"), *RESULTS.glob("sweep-*.jsonl")),
                   key=lambda p: p.stat().st_mtime)
    header = json.loads(path.read_text().splitlines()[0])
    originals = header["originals"]
    print(f"restoring {len(originals)} properties from {path.name}\n")

    order = ([n for n in ORDER_FIRST if n in originals] +
             [n for n in originals if n not in ORDER_FIRST])
    results = {}
    for name in order:
        val = originals[name]
        p = subprocess.run(["python3.11", "-c", CHILD, name, str(val)],
                           capture_output=True, text=True, timeout=90)
        out = (p.stdout or "").strip().splitlines()
        verdict = out[-1] if out else f"no output (exit {p.returncode})"
        if p.returncode != 0 and not out:
            verdict = f"child died (exit {p.returncode})"
        results[name] = verdict
        print(f"  {name:20s} -> {val!r:40s} {verdict}")
        time.sleep(0.3)

    bad = {k: v for k, v in results.items() if v != "ok"}
    print("\n" + ("ALL RESTORED" if not bad else
                  "NEEDS MANUAL ATTENTION:\n" + json.dumps(bad, indent=2)))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
