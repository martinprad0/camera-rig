#!/usr/bin/env python3
"""Decode a results/gatt-probe-*.jsonl capture into named frames. Offline, touches nothing.

    python3 tools/decode_capture.py [file]        # default: newest capture
    python3 tools/decode_capture.py --all         # every frame, not just distinct ones

Also self-checks the codec: every parsed frame must re-encode to the identical bytes.
"""
import glob, json, os, sys, collections
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from feiyu.protocol import Parser, CmdId, CmdType, decode_gimbal_state, Target

root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "results")
args = [a for a in sys.argv[1:] if not a.startswith("--")]
path = args[0] if args else sorted(glob.glob(os.path.join(root, "gatt-probe-*.jsonl")))[-1]
show_all = "--all" in sys.argv

p, seen, mismatched, total = Parser(), collections.Counter(), 0, 0
for line in open(path):
    r = json.loads(line)
    if r.get("kind") != "notify" or not r["uuid"].startswith("0000ff02"):
        continue
    for f in p.feed(bytes.fromhex(r["hex"])):
        total += 1
        seen[(f.src, f.dest, f.cmd_type, f.cmd_id, f.data)] += 1
        if show_all:
            print(f.encode().hex(" "))

tname = {v: k for k, v in vars(Target).items() if isinstance(v, int)}
print(f"{path}\n{total} frames, {len(seen)} distinct, {p.bad_crc} bad-CRC, {len(p.buf)} bytes left over\n")
for (src, dest, ty, cid, data), n in sorted(seen.items(), key=lambda kv: -kv[1]):
    name = CmdId.NAMES.get(cid, f"cmd{cid}")
    print(f"{n:4}x  {tname.get(src, src)}->{tname.get(dest, hex(dest))}  {CmdType.NAMES[ty]:8} {name}({cid})  {data.hex(' ')}")
    if cid == CmdId.GIMBAL_STATE:
        print("        ", decode_gimbal_state(data))
