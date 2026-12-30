# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Scenes of Octane's plug-in for the reference, made editable in Operandi.

The live link renders such a scene straight from the records Operandi's
LXO import keeps (plugin.py), but those can't be edited. This module turns
the plug-in's materials into this kit's Shader Tree materials
(materials.py), one per Octane material in the Shader Tree, under a
Material Group with the same polygon tag:

- an Octane Universal, Diffuse, Glossy, Specular, Metallic or Toon
  material whose pins hold plain values (or plain value nodes) becomes
  that kind, with its values;
- one with textures or other nodes on its pins becomes an Octane Node
  Tree material holding the whole tree (its JSON), so nothing is lost.

`plan(scene)` says what would be made, without changing anything; the
kit's convert command applies it.
"""
import json

from . import materials, plugin

TYPED = {
    "Universalmat": "universal",
    "Diffusemat": "diffuse",
    "Glossymat": "glossy",
    "Specularmat": "specular",
    "Metallicmat": "metallic",
    "Toonmat": "toon",
}

VALUE_CMS = {"Float", "FloatColor", "Floattexture", "RgbSpectrum", "Rgbspectrum",
             "Integer", "Boolean"}


def _plain(sub):
    """The value of a plain value node on a pin, or None."""
    if not isinstance(sub, dict) or sub.get("links") or sub.get("cm") not in VALUE_CMS:
        return None
    vals = sub.get("values") or {}
    for k in ("float", "color", "value", "texture", "integer", "enabled"):
        if k in vals:
            return vals[k]
    return None


def _field_value(field, v):
    """An Octane value as the kit field keeps it, or None when it doesn't fit."""
    kind = field["kind"]
    if isinstance(v, list):
        v = v[0] if v else None
    if v is None:
        return None
    if kind == "choice":
        for i, (_label, number) in enumerate(field["choices"]):
            if number == v:
                return i
        return None
    if kind == "check":
        return bool(v)
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def typed_values(name, tree):
    """(values, left_out) for a tree as kind `name`, or None when its pins
    hold more than plain values."""
    spec = materials.KINDS[name]
    pins = dict(tree.get("values") or {})
    for pin, sub in (tree.get("links") or {}).items():
        v = _plain(sub)
        if v is None:
            return None
        pins[pin] = v
    fields = {f["key"]: f for f in spec["fields"]}
    values, left = {}, []
    colour = pins.pop(spec["pin"], None)
    if isinstance(colour, (int, float)):
        colour = [colour] * 3
    if isinstance(colour, list) and len(colour) >= 3:
        try:
            values["color"] = [max(0.0, float(c)) for c in colour[:3]]
        except (TypeError, ValueError):
            pass
    for pin, v in sorted(pins.items()):
        f = fields.get(pin)
        if f is None or f["kind"] == "color":
            left.append(pin)
            continue
        fv = _field_value(f, v)
        if fv is None:
            left.append(pin)
        else:
            values[pin] = fv
    return values, left


def plan(scene):
    """What converting a plug-in scene makes: a list of
    {"tag", "label", "kind", "values", "left_out"} topmost first, and the
    materials left out (masks by something other than a material tag) as
    {"label", "why"}."""
    if scene is None:
        return [], []
    made, skipped = [], []
    found = []
    for m in scene.of_kind("material.octaneRenderer"):
        label = m.get("name") or "Octane Material"
        ch = m.get("channels") or {}
        if not plugin._on(ch.get("enable", 1)):
            skipped.append({"label": label, "why": "disabled"})
            continue
        src = scene.into.get((int(m["id"]), "oc_materialnode"))
        if src is None:
            skipped.append({"label": label, "why": "no Octane node linked"})
            continue
        tag = scene._scope(m)
        if tag is None:
            skipped.append({"label": label, "why": "masked by a part or selection set (not yet)"})
            continue
        found.append((scene._path(m), tag, label, src[0]))
    for _path, tag, label, node in sorted(found, key=lambda f: f[0]):
        tree = scene.tree(node)
        if not tree:
            skipped.append({"label": label, "why": "no Octane node for its tree"})
            continue
        name = TYPED.get(tree.get("cm"))
        typed = typed_values(name, tree) if name else None
        if typed is not None:
            values, left = typed
            made.append({"tag": tag, "label": label, "kind": name, "values": values,
                         "left_out": left})
        else:
            made.append({"tag": tag, "label": label, "kind": "nodes",
                         "values": {"tree": json.dumps(tree, sort_keys=True, separators=(",", ":"))}, "left_out": []})
    return made, skipped


def summary(made, skipped):
    """One line for the status."""
    kinds = {}
    for m in made:
        kinds[m["kind"]] = kinds.get(m["kind"], 0) + 1
    parts = ["%d %s" % (n, materials.KINDS[k]["label"]) for k, n in sorted(kinds.items())]
    text = "converted: " + (", ".join(parts) if parts else "nothing")
    if skipped:
        text += "; left out %d (%s)" % (len(skipped), "; ".join(
            "%s: %s" % (s["label"], s["why"]) for s in skipped[:3]))
    return text
