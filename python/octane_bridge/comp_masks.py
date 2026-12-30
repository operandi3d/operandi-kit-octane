# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Masks and track mattes of compositor layers, as After Effects has them.

A layer's masks cut it out: Cryptomatte (objects or materials picked by
name), rectangle and ellipse (in frame coordinates, 0..1 from the top
left). Each mask has a mode (add, subtract, intersect, difference), can be
inverted, feathered, expanded and faded. Octane gets them as one "mask
with layers" effect on the layer; a drawn shape is a grey PNG the service
puts over the whole frame.

A track matte uses another layer of the same comp as the mask (alpha,
alpha inverted, luma, luma inverted). The matte layer is hidden, as in AE,
and may serve several layers.

Ported from qkLiveBridge (comp.py), without Qt: shapes are drawn here.
"""

import hashlib
import json
import math
import os
import struct
import zlib

P = "NT_OUTPUT_AOV_LAYER_"
MASK_SOURCES = ("crypto", "rect", "ellipse")
MASK_LABELS = {"crypto": "Cryptomatte", "rect": "Rectangle", "ellipse": "Ellipse"}
MASK_MODES = ("add", "subtract", "intersect", "difference")
# a mask's mode as the blend mode of its layer in the mask stack
_MODE_BLEND = {"add": 10, "subtract": 23, "intersect": 14, "difference": 5}
NORMAL = 16
MATTE_MODES = ("alpha", "alpha inverted", "luma", "luma inverted")
# Octane's maskChannel: alpha, inverse alpha, luminance, inverse luminance
_MATTE_CHANNEL = (3, 7, 8, 12)
LUMINANCE = 8
# Cryptomatte passes by what they tell apart (Octane's pass ids)
CRYPTO_TYPES = {"material": 2001, "object": 2008}
MAX_SIZE = 2048


def new_mask(layer, src="crypto", **values):
    """A mask on the layer (after its others); returns it."""
    if src not in MASK_SOURCES:
        raise ValueError("mask: one of %s" % ", ".join(MASK_SOURCES))
    _blending(layer)
    masks = layer.setdefault("masks", [])
    n = 1 + max([int(m["id"].rsplit("m", 1)[1]) for m in masks] or [0])
    mask = {"id": "%sm%d" % (layer["id"], n), "src": src, "mode": "add", "invert": False,
            "feather": 0.0, "expand": 0.0, "opacity": 1.0, "on": True}
    if src == "crypto":
        mask.update(type="material", mattes=[])
    else:
        mask["box"] = [0.25, 0.25, 0.75, 0.75]
    masks.append(mask)
    update_mask(mask, **values)
    return mask


def update_mask(mask, **values):
    for key, v in values.items():
        if v is None or v == "":
            continue
        if key == "mode":
            v = _one_of(v, MASK_MODES, "mask mode")
        elif key in ("invert", "on"):
            v = bool(v)
        elif key in ("feather", "expand"):
            v = float(v)
        elif key == "opacity":
            v = max(0.0, min(1.0, float(v)))
        elif key == "type":
            if str(v) not in CRYPTO_TYPES and not str(v).isdigit():
                raise ValueError("Cryptomatte type: %s or a pass id" % ", ".join(sorted(CRYPTO_TYPES)))
            v = str(v)
        elif key == "box":
            v = _box(v)
        elif key == "mattes":
            v = _names(v)
        else:
            continue
        mask[key] = v


def pick(mask, name, how="replace"):
    """A click in the render view on a Cryptomatte mask, as in AE: replace
    (click), add (shift), remove (cmd/ctrl)."""
    names = list(mask.get("mattes") or [])
    if how == "replace":
        names = [name]
    elif how == "add" and name not in names:
        names.append(name)
    elif how == "remove" and name in names:
        names.remove(name)
    mask["mattes"] = names
    return names


# Cryptomatte types that tell materials apart (Octane's pass ids); the
# others go by geometry: qkLiveBridge found the object node names (2003)
# don't match the objects, the geometry node names (2008) do
MATERIAL_TYPES = (2001, 2002, 2006)
GEOMETRY = 2008
NOTHING_PICKED = "nothing picked: Pick Cryptomatte matte above the render"


def is_crypto(target):
    """A Cryptomatte mask or a Cryptomatte matte layer."""
    return target.get("src") == "crypto" or target.get("kind") == "cryptomatte"


def crypto_type(target):
    """The target's Cryptomatte type as Octane's pass id."""
    if target.get("src") == "crypto":
        t = str(target.get("type", "material"))
        return CRYPTO_TYPES.get(t) or int(t)
    return int((target.get("pins") or {}).get("cryptomatteType", 2001))


def crypto_names(target):
    if target.get("src") == "crypto":
        return list(target.get("mattes") or ())
    text = (target.get("pins") or {}).get("cryptomatteMattes") or ""
    return [n for n in text.split("\n") if n]


def set_crypto_names(target, names):
    if target.get("src") == "crypto":
        target["mattes"] = list(names)
    else:
        target.setdefault("pins", {})["cryptomatteMattes"] = "\n".join(names)


def pick_crypto(target, material, geometry, how="replace"):
    """A click in the render view on a Cryptomatte mask or layer, as the
    AE Cryptomatte effect takes it: replace (click), add (Shift), remove
    (Cmd). By material while the type tells materials apart, else by
    geometry (the type becomes Geometry node name). Returns the names."""
    if crypto_type(target) in MATERIAL_TYPES:
        name = material
    else:
        name = geometry
        if target.get("src") == "crypto":
            target["type"] = "object"
        else:
            target.setdefault("pins", {})["cryptomatteType"] = GEOMETRY
    if not name:
        raise ValueError("nothing to pick there")
    names = crypto_names(target)
    if how == "replace":
        names = [name]
    elif how == "add" and name not in names:
        names.append(name)
    elif how == "remove" and name in names:
        names.remove(name)
    set_crypto_names(target, names)
    return names


def crypto_note(target):
    """What a Cryptomatte row says: its picked names."""
    names = crypto_names(target)
    return "◈ " + (", ".join(names) if names else NOTHING_PICKED)


def set_matte(layers, index, matte_index, mode="alpha"):
    """Layer `index` takes layer `matte_index` as its track matte (None
    to release it)."""
    layer = layers[index]
    _blending(layer)
    if matte_index is None:
        layer.pop("matte", None)
        return
    if matte_index == index or not 0 <= matte_index < len(layers):
        raise ValueError("a track matte is another layer of the same comp")
    layer["matte"] = {"layer": layers[matte_index]["id"], "mode": _one_of(mode, MATTE_MODES, "matte mode")}


def matte_mode(value):
    """A track matte mode from its name (any case)."""
    return _one_of(str(value).lower(), MATTE_MODES, "matte mode")


def mattes_of(layers):
    """{matte layer id: [names of the layers using it]}."""
    ids = {layer["id"] for layer in layers}
    out = {}
    for layer in layers:
        m = layer.get("matte")
        if m and m["layer"] in ids and m["layer"] != layer["id"]:
            out.setdefault(m["layer"], []).append(layer.get("name") or layer["id"])
    return out


def describe(mask):
    label = MASK_LABELS[mask["src"]]
    if mask["src"] == "crypto":
        what = ", ".join(mask.get("mattes") or ()) or "nothing picked yet"
    else:
        what = "%.2f %.2f to %.2f %.2f" % tuple(mask["box"])
    extra = [mask["mode"]] + (["inverted"] if mask.get("invert") else [])
    return "%s %s (%s)%s" % (label, what, ", ".join(extra), "" if mask.get("on", True) else " off")


# ------------------------------------------------------------ to the service

def mask_element(layer, folder, size):
    """The layer's masks as one "mask with layers" effect, or None."""
    sources = []
    for mask in layer.get("masks") or ():
        if not mask.get("on", True):
            continue
        e = _mask_source(mask, len(sources) == 0, folder, size)
        if e is not None:
            sources.append(e)
    if not sources:
        return None
    return {"id": layer["id"] + "#mask", "name": "Masks", "nt": P + "MASK_WITH_LAYERS", "on": True,
            "pins": {"maskChannel": LUMINANCE, "affectOcclusionOnly": False}, "children": sources}


def _mask_source(mask, first, folder, size):
    mode, invert = mask["mode"], bool(mask.get("invert"))
    if first and mode == "subtract":
        mode, invert = "add", not invert       # a first subtracting mask: everything but it
    e = {"id": mask["id"], "name": describe(mask), "on": True,
         "blend": NORMAL if first else _MODE_BLEND[mode], "opacity": mask.get("opacity", 1.0),
         "children": _mask_effects(mask, invert, size)}
    if mask["src"] == "crypto":
        t = str(mask.get("type", "material"))
        e["nt"] = P + "BLEND_CRYPTOMATTE_MASK"
        e["pins"] = {"cryptomatteType": CRYPTO_TYPES.get(t) or int(t),
                     "cryptomatteMattes": "\n".join(mask.get("mattes") or ())}
        return e
    path = shape_png(mask["src"], mask["box"], size, folder)
    if path is None:
        return None
    e["nt"] = P + "BLEND_TEXTURE"
    e["pins"] = {}
    e["texFile"] = path
    return e


# Octane's blur radius and expand distance are parts of the image's
# width (0.005 is half a percent), with these ranges; the masks give pixels.
BLUR_MAX = 1.0
EXPAND_MAX = 0.02


def image_part(px, size, limit):
    """Pixels of the render's width as Octane's part of the width, kept in
    Octane's range (Leo, 2026-12-15: 10 px feather was 10 widths, and the
    mask vanished)."""
    width = max(1.0, float(size[0] if size else 1920))
    return max(-limit, min(limit, float(px) / width))


def _mask_effects(mask, invert, size=None):
    fx = []
    if abs(float(mask.get("expand", 0.0))) > 1e-6:
        fx.append({"id": mask["id"] + "#exp", "name": "", "nt": P + "EXPAND_CONTRACT", "on": True,
                   "pins": {"distance": image_part(mask["expand"], size, EXPAND_MAX)}})
    if float(mask.get("feather", 0.0)) > 1e-6:
        fx.append({"id": mask["id"] + "#blur", "name": "", "nt": P + "BLUR", "on": True,
                   "pins": {"radius": image_part(mask["feather"], size, BLUR_MAX)}})
    if invert:
        # a Cryptomatte mask is white with its coverage as alpha: invert both;
        # a drawn shape is opaque: the colour only
        fx.append({"id": mask["id"] + "#inv", "name": "", "nt": P + "INVERT", "on": True,
                   "pins": {"colorChannelGroup": 0 if mask["src"] == "crypto" else 1,
                            "invertColorSpace": 2}})
    return fx


def track_mattes(elems, layers):
    """Elements (as comps_op builds them, same order as `layers`) with a
    track matte get a copy of their matte layer as a mask; the matte layer
    itself is hidden, as in After Effects."""
    by_id = {e["id"]: e for e in elems}
    hide = set()
    for layer in layers:
        m = layer.get("matte")
        e = by_id.get(layer["id"])
        if not m or e is None or m["layer"] not in by_id or m["layer"] == layer["id"]:
            continue
        src = _renamed(by_id[m["layer"]], "@" + layer["id"])
        src.update(on=True, blend=NORMAL, opacity=1.0)
        src.pop("blendName", None)
        tm = {"id": layer["id"] + "#tm", "name": "Track matte", "nt": P + "MASK_WITH_LAYERS", "on": True,
              "pins": {"maskChannel": _MATTE_CHANNEL[MATTE_MODES.index(m["mode"])],
                       "affectOcclusionOnly": False}, "children": [src]}
        if layer.get("kind") == "comp":
            # a pre-comp's group: the matte goes over its layers
            e["children"] = (e.get("children") or []) + [tm]
        elif "blend" in e:
            e["children"] = [tm] + (e.get("children") or [])
        else:
            e.setdefault("_adjmask", []).append(tm)
        hide.add(m["layer"])
    solo = {layer["id"] for layer in layers if layer.get("solo")}
    for i in hide - solo:
        # a solo matte layer shows itself: how to look at a matte, as AE's
        # solo does
        by_id[i]["on"] = False
    return hide


def wrap_adjusted(elems):
    """An adjustment layer with masks or a track matte, as qkLiveBridge
    builds it: Octane has no "result below" to cut out, so it becomes a
    layer group of a copy of the stack below, the adjustment and its
    masks, blended Normal over the stack: the adjustment shows only
    inside its masks, as in After Effects (Octane composites the layers
    below twice)."""
    out = []
    for e in elems:
        masks = e.pop("_adjmask", None)
        if not masks or not e.get("on", True):
            out.append(e)
            continue
        below = [_renamed(x, "@" + e["id"]) for x in out]
        out.append({"id": e["id"] + "#adj", "name": e.get("name", ""), "nt": P + "BLEND_LAYERS",
                    "on": True, "blend": NORMAL, "opacity": 1.0, "pins": {},
                    "children": below + [e] + masks})
    return out


def renamed(e, suffix):
    """A copy of an element with its ids (and its children's) suffixed."""
    return _renamed(e, suffix)


def _renamed(e, suffix):
    c = dict(e)
    c["id"] = e["id"] + suffix
    if e.get("children"):
        c["children"] = [_renamed(x, suffix) for x in e["children"]]
    return c


# ------------------------------------------------------------ drawn shapes

def shape_png(src, box, size, folder):
    """The shape white on black at the render's aspect (at most 2048 px),
    as a PNG named by its content; None for an empty shape."""
    x0, y0, x1, y1 = _box(box)
    if x1 - x0 < 1e-6 or y1 - y0 < 1e-6:
        return None
    w, h = (max(1, int(v)) for v in size)
    k = float(MAX_SIZE) / max(w, h)
    if k < 1.0:
        w, h = int(w * k), int(h * k)
    w, h = max(16, w), max(16, h)
    key = hashlib.sha1(json.dumps([src, [x0, y0, x1, y1], w, h]).encode()).hexdigest()[:16]
    path = os.path.join(folder, "mask_%s.png" % key)
    if os.path.exists(path):
        return path
    rows = draw(src, (x0 * w, y0 * h, x1 * w, y1 * h), w, h)
    os.makedirs(folder, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(png_grey(rows, w, h))
    os.replace(tmp, path)
    return path


def draw(src, box, w, h):
    """Rows of grey bytes: the rectangle or ellipse in pixel coordinates,
    edges antialiased (coverage of each pixel)."""
    x0, y0, x1, y1 = box
    rows = []
    if src == "rect":
        cols = bytes(_span(x0, x1, x) for x in range(w))
        for y in range(h):
            cy = _cover(y0, y1, y)
            rows.append(cols if cy >= 1.0 else bytes(int(round(c * cy)) for c in cols) if cy > 0 else bytes(w))
        return rows
    cx, cy, rx, ry = (x0 + x1) / 2.0, (y0 + y1) / 2.0, (x1 - x0) / 2.0, (y1 - y0) / 2.0

    def half(y):                              # half the width at height y
        d = (y - cy) / ry
        return rx * math.sqrt(1.0 - d * d) if abs(d) < 1.0 else 0.0
    s = 4                                     # 4 x 4 samples on the edge
    for y in range(h):
        row = bytearray(w)
        ys = (y, y + 1.0) if not y <= cy <= y + 1 else (y, cy, y + 1.0)
        widths = [half(v) for v in ys]
        inner, outer = min(widths), max(widths)
        a, b = int(math.ceil(cx - inner)), int(math.floor(cx + inner))
        if b > a:
            a, b = max(0, a), min(w, b)
            row[a:b] = b"\xff" * (b - a)
        lo, hi = max(0, int(cx - outer) - 1), min(w, int(cx + outer) + 2)
        for x in list(range(lo, max(lo, a))) + list(range(min(hi, max(b, a)), hi)):
            if inner > 0 and a <= x < b:
                continue
            n = sum(1 for i in range(s) for j in range(s)
                    if ((x + (i + 0.5) / s - cx) / rx) ** 2 + ((y + (j + 0.5) / s - cy) / ry) ** 2 <= 1.0)
            row[x] = int(round(255.0 * n / (s * s)))
        rows.append(bytes(row))
    return rows


def _cover(a, b, i):
    return max(0.0, min(b, i + 1.0) - max(a, float(i)))


def _span(a, b, i):
    return int(round(255 * _cover(a, b, i)))


def png_grey(rows, w, h):
    raw = b"".join(b"\x00" + r for r in rows)

    def chunk(kind, data):
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


# ------------------------------------------------------------ helpers

def _blending(layer):
    """Every layer takes masks and a track matte: a blending one cuts
    itself out, an adjustment layer works only inside them (wrap_adjusted)."""
    if not layer.get("kind"):
        raise ValueError("masks and track mattes go on a layer")


def _one_of(v, names, what):
    text = str(v).strip().lower().replace("_", " ")
    if text.isdigit() and int(text) < len(names):
        return names[int(text)]
    if text not in names:
        raise ValueError("%s: one of %s" % (what, ", ".join(names)))
    return text


def _box(v):
    if isinstance(v, str):
        v = [x for x in v.replace(",", " ").split() if x]
    vals = [max(0.0, min(1.0, float(x))) for x in v]
    if len(vals) != 4:
        raise ValueError("a box is four numbers: left top right bottom, 0..1")
    x0, y0, x1, y1 = vals
    return [min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)]


def parse_names(v):
    """Names from a text (commas or lines) or a list."""
    return _names(v)


def _names(v):
    if isinstance(v, str):
        v = v.replace("\n", ",").split(",")
    return [str(x).strip() for x in v if str(x).strip()]
