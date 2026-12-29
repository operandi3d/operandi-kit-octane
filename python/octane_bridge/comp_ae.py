# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""The comps described for After Effects: what the After Effects Export
kit (ae_export, `comps:` argument) rebuilds as AE comps over the rendered
passes.

The file (`<name>.comps.json`, format 1) holds the render's size, frame
rate and range, and per comp its layers bottom first, as the compositor
keeps them: kind and label, the pass it reads and the folder of that
pass's frames (renderAnimation passes:true writes them), blend mode,
opacity, on, start/end frames, keyed values per frame, the track matte
(by its index in the list) and mode, masks and effects with their values.
Everything Octane-only (pins by name, display transforms) stays in the
file, so the importer can say what it could not rebuild.
"""
import json
import os

from . import compositor
from .render_job import frame_path, pass_folder

FORMAT = 1


def describe(comps, render, pattern, frames, values_at=None):
    """The description as a dict. render: the snapshot's render (width,
    height) and time (fps); pattern: renderAnimation's path; frames: the
    frames rendered; values_at(frame) -> {channel: value} for keyed
    layer values (comp_time)."""
    from . import comp_time
    first = frames[0] if frames else 0
    out = {"format": FORMAT, "width": int(render.get("width", 1920)),
           "height": int(render.get("height", 1080)), "fps": float(render.get("fps", 24.0)),
           "start": first, "end": frames[-1] if frames else first,
           "beauty": frame_path(pattern, first), "comps": []}
    per_frame = {f: (values_at(f) if values_at else {}) for f in frames}
    for c in comps:
        layers = c.get("layers") or []
        ids = [layer["id"] for layer in layers]
        out_layers = []
        for layer in layers:
            e = _layer(layer, pattern, first)
            keys = {}
            for key in layer.get("keys") or ():
                name = comp_time.channel(layer["id"], key)
                track = [[f, comp_time._value(key, per_frame[f][name])] for f in frames
                         if per_frame[f].get(name) is not None]
                if track:
                    keys[key] = track
            if keys:
                e["keys"] = keys
            m = layer.get("matte")
            if m and m["layer"] in ids:
                e["matte"] = {"index": ids.index(m["layer"]), "mode": m["mode"]}
            out_layers.append(e)
        out["comps"].append({"name": c["name"], "on": c.get("on", True), "layers": out_layers})
    return out


def _layer(layer, pattern, first):
    kind = compositor._kind(layer["kind"])
    e = {"name": compositor.layer_text(0, layer, detail=False)[2:], "kind": layer["kind"],
         "label": kind[1], "category": kind[4], "on": layer.get("on", True),
         "source": layer["kind"] in compositor.SOURCES}
    for key in ("start", "end", "file", "amount"):
        if layer.get(key) is not None:
            e[key] = layer[key]
    if layer.get("pins"):
        e["pins"] = dict(layer["pins"])
    if e["source"]:
        e["blend"] = layer.get("blend", "Normal")
        e["opacity"] = layer.get("opacity", 1.0)
    if layer["kind"] == "pass":
        e["pass"] = layer.get("pass", "Beauty")
        if e["pass"].lower() == "beauty":
            e["footage"] = frame_path(pattern, first)
        else:
            e["footage"] = os.path.join(pass_folder(pattern, e["pass"]),
                                        os.path.basename(frame_path(pattern, first)))
    if layer.get("effects"):
        e["effects"] = [_layer(x, pattern, first) for x in layer["effects"]]
    if layer.get("masks"):
        e["masks"] = [dict(m) for m in layer["masks"]]
    return e


def write(path, description):
    path = os.path.abspath(os.path.expanduser(path))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(description, f, indent=1)
    os.replace(tmp, path)
    return path


def default_path(pattern):
    """Beside the frames: <folder>/<name>.comps.json."""
    base = os.path.basename(frame_path(pattern, 0))
    stem = base.split(".")[0].rstrip("_0123456789") or "render"
    return os.path.join(os.path.dirname(frame_path(pattern, 0)), stem + ".comps.json")
