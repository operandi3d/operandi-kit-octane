# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Leonard Billeke
"""The compositor: comps made of layers over Octane's render passes, built
by the service as Octane output AOVs (op `comps`). Octane composites again
when a layer changes, without rendering again.

A comp is a stack of layers, layer 1 at the bottom: render passes blended
over each other, the camera's imager and post processing, and adjustments
(brightness, contrast, saturation, hue) of everything below. The comps are
kept with the scene in a tag of the render camera (`octaneComps`), and in
the bridge folder when there is no render camera.

Provisional: Octane's node and pin names for the adjustment layers and the
blend modes are taken from Octane's documentation, not checked in a running
Octane; the service leaves out a layer whose node Octane doesn't have (and
lists the ones it has in out/comp_layers.json).
"""

import base64
import json
import os

TAG = "octaneComps"

# (kind, label, Octane node, the pin its amount goes to)
KINDS = (
    ("pass", "Render Pass", "NT_OUTPUT_AOV_LAYER_BLEND_RENDER_AOV", None),
    ("imager", "Imager and Post", "NT_OUTPUT_AOV_LAYER_APPLY_IMAGER_AND_POST_PROCESSING", None),
    ("brightness", "Brightness", "NT_OUTPUT_AOV_LAYER_ADJUST_BRIGHTNESS", "brightness"),
    ("contrast", "Contrast", "NT_OUTPUT_AOV_LAYER_ADJUST_CONTRAST", "contrast"),
    ("saturation", "Saturation", "NT_OUTPUT_AOV_LAYER_ADJUST_SATURATION", "saturation"),
    ("hue", "Hue", "NT_OUTPUT_AOV_LAYER_ADJUST_HUE", "hue"),
)
KIND_NAMES = [k[0] for k in KINDS]
BLENDS = ("Normal", "Add", "Multiply", "Screen", "Overlay", "Subtract",
          "Darken", "Lighten", "Difference")


def _kind(name):
    for k in KINDS:
        if k[0] == name:
            return k
    raise ValueError("no layer kind %s (one of %s)" % (name, ", ".join(KIND_NAMES)))


def new_comp(comps, name=None):
    """A new empty comp at the end; returns its index (0-based)."""
    n = 1 + max([int(c["id"][1:]) for c in comps if c["id"][1:].isdigit()] or [0])
    comps.append({"id": "c%d" % n, "name": name or "Comp %d" % n, "on": True,
                  "layers": [], "next": 1})
    return len(comps) - 1


def new_layer(comp, kind="pass", pass_name="Beauty", blend="Normal",
              opacity=1.0, amount=0.0, on=True, at=None):
    """A layer on top (or at index `at`); returns its index."""
    _kind(kind)
    layer = {"id": "%sl%d" % (comp["id"], comp.get("next", 1)), "kind": kind,
             "pass": pass_name or "Beauty", "blend": blend if blend in BLENDS else "Normal",
             "opacity": max(0.0, min(1.0, float(opacity))), "amount": float(amount),
             "on": bool(on)}
    comp["next"] = comp.get("next", 1) + 1
    layers = comp["layers"]
    at = len(layers) if at is None else max(0, min(len(layers), at))
    layers.insert(at, layer)
    return at


def update_layer(layer, **values):
    for key in ("kind", "pass", "blend", "opacity", "amount", "on"):
        if values.get(key) is None:
            continue
        v = values[key]
        if key == "kind":
            _kind(v)
        elif key == "blend" and v not in BLENDS:
            continue
        elif key == "opacity":
            v = max(0.0, min(1.0, float(v)))
        elif key == "amount":
            v = float(v)
        elif key == "on":
            v = bool(v)
        layer[key] = v


def move_layer(comp, index, by):
    """Moves layer `index` up (by > 0, toward the top) or down; returns
    its new index."""
    layers = comp["layers"]
    if not 0 <= index < len(layers):
        return index
    to = max(0, min(len(layers) - 1, index + by))
    layers.insert(to, layers.pop(index))
    return to


def describe(comps, comp_index=None):
    """Lines for the panel: each comp, and the layers of the chosen one
    (top first, as a stack reads)."""
    if not comps:
        return ["No comps yet: New Comp starts one."]
    lines = []
    for i, c in enumerate(comps):
        mark = ">" if i == comp_index else " "
        lines.append("%s %d %s (%d layers)%s" % (mark, i + 1, c["name"], len(c["layers"]),
                                                "" if c.get("on", True) else ", off"))
    if comp_index is not None and 0 <= comp_index < len(comps):
        layers = comps[comp_index]["layers"]
        for i in range(len(layers) - 1, -1, -1):
            lines.append("    " + layer_text(i, layers[i]))
    return lines


def layer_text(i, layer, detail=True):
    label = dict((k[0], k[1]) for k in KINDS)[layer["kind"]]
    if layer["kind"] == "pass":
        text = "%d %s, %s %d%%" % (i + 1, layer["pass"], layer["blend"], round(layer["opacity"] * 100))
    elif layer["kind"] == "imager":
        text = "%d %s" % (i + 1, label)
    else:
        text = "%d %s %g" % (i + 1, label, layer["amount"])
    text += "" if layer.get("on", True) else " (off)"
    if not detail:
        return text
    from .comp_time import keys_text, range_text
    return text + range_text(layer) + keys_text(layer)


def _pass_id(passes, name):
    for p in passes:
        if str(p.get("name", "")).lower() == str(name).lower():
            return p.get("id")
    if str(name).lower() == "beauty":
        return 0
    return None


def comps_op(comps, passes):
    """The service's `comps` op. A pass layer reads its pass by name
    (Octane's list, out/aovs.json); one Octane doesn't have is left out
    and named in the second value."""
    out, missing = [], []
    for c in comps:
        layers = []
        for layer in c["layers"]:
            kind = _kind(layer["kind"])
            e = {"id": layer["id"], "name": layer_text(0, layer, detail=False)[2:], "nt": kind[2],
                 "on": layer.get("on", True), "pins": {}}
            if layer["kind"] == "pass":
                pid = _pass_id(passes, layer["pass"])
                if pid is None:
                    missing.append(layer["pass"])
                    continue
                e["pins"]["input"] = pid
                e["blendName"] = layer["blend"]
                e["opacity"] = layer["opacity"]
            elif kind[3]:
                e["pins"][kind[3]] = layer["amount"]
            layers.append(e)
        out.append({"id": c["id"], "name": c["name"], "on": c.get("on", True), "layers": layers})
    return {"op": "comps", "comps": out}, missing


def encode(comps):
    text = json.dumps(comps, separators=(",", ":"))
    return "b64:" + base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii")


def decode(text):
    if not text:
        return []
    try:
        if text.startswith("b64:"):
            text = base64.urlsafe_b64decode(text[4:].encode("ascii")).decode("utf-8")
        comps = json.loads(text)
    except (ValueError, TypeError):
        return []
    return comps if isinstance(comps, list) else []


class Store:
    """Where the comps are kept: the render camera's tag, else a file."""

    def __init__(self, folder, tag_get=None, tag_set=None):
        self.path = os.path.join(folder, "comps.json")
        self.tag_get = tag_get
        self.tag_set = tag_set

    def load(self, camera):
        if camera is not None and self.tag_get is not None:
            comps = decode(self.tag_get(camera, TAG))
            if comps:
                return comps
        try:
            with open(self.path) as f:
                return decode(f.read())
        except OSError:
            return []

    def save(self, camera, comps):
        if camera is not None and self.tag_set is not None:
            self.tag_set(camera, TAG, encode(comps) if comps else "")
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "w") as f:
            f.write(json.dumps(comps, indent=1))
