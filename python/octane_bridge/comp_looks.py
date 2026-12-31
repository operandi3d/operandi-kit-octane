# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Building a look in the compositor: the tone curve's points, looks kept
as files to use on other comps and scenes, effects copied from layer to
layer, and the comp as it is before its look.

A look file holds a comp's layers without what belongs to one shot: keys,
bars and pre-comps. Used on another comp it brings the adjustment
layers alone; as a new comp it brings every layer, the passes by name.
"""
import copy
import json
import os
import re

from . import comp_masks, compositor
from .exchange import write_atomic

FOLDER = "~/Documents/Octane Renders/Looks"
VERSION = 1

# -- the tone curve ---------------------------------------------------------------

CURVE = "curve_"
# (pin, label, where it stands on the curve)
_ALL = (("black", "Black", 0.0), ("shadows", "Shadows", 0.25), ("midtones", "Midtones", 0.5),
        ("highlights", "Highlights", 0.75), ("white", "White", 1.0))
_ONE = _ALL[1:4]
CHANNELS = (("primary", "", _ALL), ("red", "Red", _ONE), ("green", "Green", _ONE), ("blue", "Blue", _ONE))


def curve_pin(channel, name):
    return CURVE + (name if channel == "primary" else channel + "_" + name)


def curve_fields():
    """(pin, label, default, group) of each point that can be moved."""
    return [(curve_pin(channel, name), label, x, group or None)
            for channel, group, points in CHANNELS for name, label, x in points]


def split_curve(pins, keyed=()):
    """(Octane's own pins, {channel: points}). A straight curve has no
    points: Octane's own start, which changes nothing. A point left where
    it is doesn't hold the curve, which would dip beside a raised one (the
    shadows darker when only the midtones rise). One of the `keyed` pins
    always counts, so the curve doesn't jump as it passes its place."""
    own = {k: v for k, v in pins.items() if not k.startswith(CURVE)}
    top = max(1.0, float(own.get("customCurveMaxValue", 1.0)))
    out = {}
    for channel, _, points in CHANNELS:
        ys = [(x, float(pins.get(curve_pin(channel, name), x))) for name, _, x in points]
        if all(abs(x - y) < 1e-6 for x, y in ys):
            out[channel] = []
            continue
        fixed = [x for name, _, x in points if curve_pin(channel, name) in keyed]
        ys = [(x, y) for x, y in ys if x in (0.0, 1.0) or x in fixed or abs(x - y) >= 1e-6]
        if channel != "primary":
            ys = [(0.0, 0.0)] + ys + [(1.0, 1.0)]
        out[channel] = [[x * top, max(0.0, min(1.0, y)) * top] for x, y in ys]
    return own, out


# -- look files -------------------------------------------------------------------

def folder():
    return os.path.expanduser(FOLDER)


def _file_name(name):
    clean = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", str(name or "")).strip(" .")
    if not clean:
        raise ValueError("a look needs a name")
    return clean


def path_of(name):
    return os.path.join(folder(), _file_name(name) + ".json")


def names():
    try:
        found = [f[:-5] for f in os.listdir(folder()) if f.endswith(".json") and not f.startswith(".")]
    except OSError:
        return []
    return sorted(found, key=str.lower)


def _targets(layer):
    return [layer] + list(layer.get("effects") or ()) + list(layer.get("masks") or ())


def _plain_layers(layers):
    """Copies without what belongs to one shot."""
    out = [copy.deepcopy(l) for l in layers if l["kind"] != "comp"]
    kept = {l["id"] for l in out}
    for l in out:
        for key in ("start", "end", "solo", "look", "follow"):
            l.pop(key, None)
        for t in _targets(l):
            t.pop("keys", None)
        if (l.get("matte") or {}).get("layer") not in kept:
            l.pop("matte", None)
    return out


def save(comp):
    """The comp as a look file; returns the name it got (one that is taken
    gets a number)."""
    layers = _plain_layers(comp["layers"])
    if not layers:
        raise ValueError("%s has no layers to keep" % comp["name"])
    base = name = _file_name(comp["name"])
    n = 1
    while os.path.exists(path_of(name)):
        n += 1
        name = "%s %d" % (base, n)
    os.makedirs(folder(), exist_ok=True)
    write_atomic(path_of(name), json.dumps({"version": VERSION, "name": name, "layers": layers}, indent=1))
    return name


def load(name):
    """A look file's layers. Someone else may have written it: anything
    that isn't a look is turned down."""
    try:
        with open(path_of(name), encoding="utf-8") as f:
            data = json.load(f)
        layers = data["layers"]
        for l in layers:
            compositor._kind(l["kind"])
            for t in _targets(l):
                if not isinstance(t["id"], str):
                    raise ValueError("a layer without an id")
            for e in l.get("effects") or ():
                compositor._kind(e["kind"])
            for m in l.get("masks") or ():
                comp_masks.describe(m)
    except OSError:
        raise ValueError("no look %s" % name)
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise ValueError("%s can't be read as a look: %s" % (name, e))
    return _plain_layers(layers)


def delete(name):
    """Out of the list; the file stays in the folder's Deleted."""
    kept = os.path.join(folder(), "Deleted")
    try:
        os.makedirs(kept, exist_ok=True)
        os.replace(path_of(name), os.path.join(kept, _file_name(name) + ".json"))
    except OSError:
        raise ValueError("no look %s" % name)


def _put(comp, layers):
    """The layers on top of the comp, with ids of its own."""
    ids = {}
    for l in layers:
        old = l["id"]
        ids[old] = new = "%sl%d" % (comp["id"], comp.get("next", 1))
        comp["next"] = comp.get("next", 1) + 1
        for t in _targets(l):
            t["id"] = new + t["id"][len(old):]
        comp["layers"].append(l)
    for l in layers:
        matte = l.get("matte")
        if matte:
            if matte["layer"] in ids:
                matte["layer"] = ids[matte["layer"]]
            else:
                l.pop("matte")


def apply(comp, name):
    """The look's adjustment layers on top of the comp, in place of those of
    the look it had. Returns (new layers, layers that went)."""
    layers = [l for l in load(name) if l["kind"] not in compositor.SOURCES]
    if not layers:
        raise ValueError("%s has no adjustment layers: use it as a new comp" % name)
    gone = [l for l in comp["layers"] if l.get("look")]
    comp["layers"][:] = [l for l in comp["layers"] if l not in gone]
    for l in layers:
        l["look"] = name
    _put(comp, layers)
    return layers, gone


def as_comp(comps, name):
    """The whole look as a new comp; returns its index."""
    layers = load(name)
    at = compositor.new_comp(comps, name)
    _put(comps[at], layers)
    return at


# -- effects from layer to layer ----------------------------------------------------

CLIP = []


def copy_effects(layer, child):
    """The chosen effect, or all of the layer's."""
    fx = [child] if child is not None and child in (layer.get("effects") or ()) else layer.get("effects")
    if not fx:
        raise ValueError("The layer has no effects to copy")
    CLIP[:] = copy.deepcopy(fx)
    for e in CLIP:
        e.pop("keys", None)
    return len(CLIP)


def paste_effects(layer):
    if not CLIP:
        raise ValueError("Copy a layer's effects first")
    for e in CLIP:
        new = compositor.add_effect(layer, e["kind"])
        new.update({k: v for k, v in copy.deepcopy(e).items() if k != "id"})


# -- before and after -----------------------------------------------------------------

def before(comps):
    """The comps without their look: no effects and no adjustments. What
    turns the render into a picture for the screen stays."""
    out = copy.deepcopy(comps)
    for c in out:
        for l in c["layers"]:
            if l["kind"] in compositor.SOURCES:
                l.pop("effects", None)
            elif compositor._kind(l["kind"])[4] != "Display":
                l["on"] = False
    return out
