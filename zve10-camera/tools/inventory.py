#!/usr/bin/env python3.11
"""Dump the camera's entire libgphoto2 surface: every node, every choice.

Read-only, so it cannot wedge the body: one session, one full tree read, no
writes at all. This is the map the write benchmarks are planned from -- it says
which nodes exist, which are writable *right now*, and exactly what values each
one will accept.

Also lists storage and on-card objects, because "how many pictures can I pull
and how fast" is a separate question from "what can I set".

    toolbox run -c python python3.11 tools/inventory.py
"""

import json
import sys
import time
from pathlib import Path

import gphoto2 as gp

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "results"

TYPE_NAMES = {
    gp.GP_WIDGET_WINDOW: "WINDOW", gp.GP_WIDGET_SECTION: "SECTION",
    gp.GP_WIDGET_TEXT: "TEXT", gp.GP_WIDGET_RANGE: "RANGE",
    gp.GP_WIDGET_TOGGLE: "TOGGLE", gp.GP_WIDGET_RADIO: "RADIO",
    gp.GP_WIDGET_MENU: "MENU", gp.GP_WIDGET_BUTTON: "BUTTON",
    gp.GP_WIDGET_DATE: "DATE",
}


def walk(widget, path=""):
    name = widget.get_name()
    here = f"{path}/{name}" if path else f"/{name}"
    wtype = widget.get_type()
    if wtype in (gp.GP_WIDGET_WINDOW, gp.GP_WIDGET_SECTION):
        for i in range(widget.count_children()):
            yield from walk(widget.get_child(i), here)
        return
    node = {"path": here, "name": name, "label": widget.get_label(),
            "type": TYPE_NAMES.get(wtype, str(wtype)),
            "readonly": bool(widget.get_readonly())}
    try:
        node["value"] = str(widget.get_value())
    except gp.GPhoto2Error as e:
        node["value"] = f"<unreadable: {e}>"
    if wtype in (gp.GP_WIDGET_RADIO, gp.GP_WIDGET_MENU):
        node["choices"] = [widget.get_choice(i)
                           for i in range(widget.count_choices())]
    elif wtype == gp.GP_WIDGET_RANGE:
        lo, hi, step = widget.get_range()
        node["range"] = {"min": lo, "max": hi, "step": step}
    yield node


def storage(camera):
    out = []
    try:
        for info in camera.get_storageinfo():
            out.append({k: getattr(info, k) for k in
                        ("description", "capacitykbytes", "freekbytes",
                         "freeimages", "basedir")
                        if hasattr(info, k)})
    except gp.GPhoto2Error as e:
        out.append({"error": str(e)})
    return out


def files(camera, folder="/", depth=0):
    """Every object on the card, with size -- the download-bandwidth worklist."""
    found = []
    if depth > 6:
        return found
    try:
        for name, _ in camera.folder_list_files(folder):
            try:
                info = camera.file_get_info(folder, name)
                found.append({"folder": folder, "name": name,
                              "bytes": info.file.size,
                              "mime": info.file.type})
            except gp.GPhoto2Error as e:
                found.append({"folder": folder, "name": name, "error": str(e)})
        for name, _ in camera.folder_list_folders(folder):
            found += files(camera, folder.rstrip("/") + "/" + name, depth + 1)
    except gp.GPhoto2Error as e:
        found.append({"folder": folder, "error": str(e)})
    return found


def main():
    RESULTS.mkdir(exist_ok=True)
    path = RESULTS / f"inventory-{time.strftime('%Y%m%d-%H%M%S')}.json"

    camera = gp.Camera()
    camera.init()
    try:
        t0 = time.perf_counter()
        cfg = camera.get_config()
        tree_ms = (time.perf_counter() - t0) * 1000
        nodes = list(walk(cfg))
        abilities = camera.get_abilities()
        doc = {
            "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "transport": "A (USB, PC Remote)",
            "driver": abilities.model,
            "operations": abilities.operations,
            "tree_read_ms": round(tree_ms, 1),
            "counts": {
                "nodes": len(nodes),
                "writable": sum(1 for n in nodes if not n["readonly"]),
                "readonly": sum(1 for n in nodes if n["readonly"]),
            },
            "nodes": nodes,
            "storage": storage(camera),
            "files": files(camera),
        }
    finally:
        camera.exit()

    path.write_text(json.dumps(doc, indent=1))
    print(f"{doc['counts']['nodes']} nodes "
          f"({doc['counts']['writable']} writable), "
          f"tree read {doc['tree_read_ms']} ms")
    print(f"{len(doc['files'])} object(s) on card, "
          f"{sum(f.get('bytes', 0) for f in doc['files'])/1e6:.1f} MB")
    for s in doc["storage"]:
        print(" storage:", json.dumps(s))
    print(f"\n-> {path}")


if __name__ == "__main__":
    main()
