#!/usr/bin/env python3
"""Regenerate tools/feiyu/ids.json from the decompiled app (needs decompiled/scorp/).

    env/setup.sh; toolbox run -c dev env/jadx/bin/jadx --no-res -d decompiled/scorp apk/*.apk
    python3 tools/extract_ids.py
"""
import json, os, re
base = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "decompiled/scorp/sources/com/feiyutech/lib/gimbal/protocol")
def consts(text):
    return {m.group(1): int(m.group(2)) for m in re.finditer(r"public static final int (\w+) = (\d+);", text)}
ak = open(f"{base}/AkProtocol.java").read()
def sect(name):
    """Constants of the nested class `name`, i.e. the text from `class name` to the next class."""
    return consts(re.split(r"public static final class ", ak.split(f"public static final class {name} ", 1)[1])[0])
out = {"AkProtocol.CmdId": sect("CmdId"), "AkProtocol.Target": sect("Target"), "AkProtocol.CmdType": sect("CmdType"),
       "UserParamId": consts(open(f"{base}/UserParamId.java").read()),
       "SysParamId": consts(open(f"{base}/SysParamId.java").read())}
dst = os.path.join(os.path.dirname(os.path.abspath(__file__)), "feiyu", "ids.json")
json.dump(out, open(dst, "w"), indent=1, sort_keys=True)
print({k: len(v) for k, v in out.items()}, "->", dst)
