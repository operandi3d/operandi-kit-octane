# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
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

# (kind, label, Octane node suffix, the pin its amount goes to, category).
# The first six are the kit's first kinds, in their first order (panel
# indices in saved scenes).
# A layer's other values are Octane pins by name (`pins`), checked against
# what Octane lists (out/comp_layers.json, comp action:types).
KINDS = (
    ("pass", "Render Pass", "BLEND_RENDER_AOV", None, "Layers"),
    ("imager", "Imager and Post", "APPLY_IMAGER_AND_POST_PROCESSING", None, "Display"),
    ("brightness", "Brightness", "ADJUST_BRIGHTNESS", "luminance", "Colour"),
    ("contrast", "Contrast", "ADJUST_CONTRAST", "contrast", "Colour"),
    ("saturation", "Saturation", "ADJUST_SATURATION", "saturation", "Colour"),
    ("hue", "Hue", "ADJUST_HUE", "hue", "Colour"),
    ("lightmixer", "Light Mixer", "BLEND_LIGHT_MIXER", None, "Layers"),
    ("solid", "Solid Colour", "BLEND_SOLID_COLOR", None, "Layers"),
    # a texture layer: the image placed, moved, scaled and turned (comp_image)
    ("image", "Image", "BLEND_TEXTURE", None, "Layers"),
    ("cryptomatte", "Cryptomatte Matte", "BLEND_CRYPTOMATTE_MASK", None, "Layers"),
    # another comp as one layer (Leo, 2026-12-15): Octane's layer group
    ("comp", "Pre-comp", "BLEND_LAYERS", None, "Layers"),
    ("whitebalance", "White Balance", "ADJUST_WHITE_BALANCE", None, "Colour"),
    ("gamma", "Gamma", "APPLY_GAMMA_CURVE", None, "Colour"),
    ("response", "Camera Response Curve", "APPLY_CAMERA_RESPONSE_CURVE", None, "Colour"),
    ("invert", "Invert", "INVERT", None, "Colour"),
    ("opacity", "Opacity", "ADJUST_OPACITY", "opacity", "Colour"),
    ("bloom", "Bloom", "ADD_BLOOM", None, "Light"),
    ("glare", "Glare", "ADD_GLARE", None, "Light"),
    ("flare", "Lens Flare", "ADD_LENS_FLARE", None, "Light"),
    ("vignette", "Vignette", "ADD_VIGNETTE", None, "Light"),
    ("aberration", "Chromatic Aberration", "ADD_CHROMATIC_ABERRATION", None, "Light"),
    ("highlights", "Boost Highlights", "BOOST_HIGHLIGHTS", None, "Light"),
    ("blur", "Blur", "BLUR", "radius", "Blur and Sharpen"),
    ("sharpen", "Sharpen", "SHARPEN", None, "Blur and Sharpen"),
    ("hotpixels", "Remove Hot Pixels", "REMOVE_HOT_PIXELS", None, "Blur and Sharpen"),
    ("denoise", "Denoise (OIDN)", "OPEN_IMAGE_DENOISE", None, "Blur and Sharpen"),
    ("expand", "Expand / Contract", "EXPAND_CONTRACT", "distance", "Matte"),
    ("maprange", "Map Range", "MAP_RANGE", None, "Utility"),
    ("clamp", "Clamp", "CLAMP", None, "Utility"),
    ("dither", "Dither", "DITHER", None, "Utility"),
    ("agx", "Display: AgX", "CONVERT_FOR_SDR_DISPLAY_AGX", None, "Display"),
    ("aces", "Display: ACES", "CONVERT_FOR_SDR_DISPLAY_ACES", None, "Display"),
    ("smooth", "Display: Smooth", "CONVERT_FOR_SDR_DISPLAY_SMOOTH", None, "Display"),
    ("basic", "Display: Basic", "CONVERT_FOR_SDR_DISPLAY_BASIC", None, "Display"),
    # at the end: the panel keeps a kind by its place
    ("curve", "Curves", "APPLY_CUSTOM_CURVE", None, "Colour"),
    ("lut", "LUT", "APPLY_LUT", None, "Colour"),
    ("ociolook", "OCIO Look", "APPLY_OCIO_LOOK", None, "Colour"),
)
KIND_NAMES = [k[0] for k in KINDS]
CATEGORIES = tuple(dict.fromkeys(k[4] for k in KINDS))
# Kinds that blend over the layers below (they have a mode and opacity);
# the others change everything below them (adjustment layers), or only
# their own layer when they are one of its effects.
SOURCES = ("pass", "lightmixer", "solid", "image", "cryptomatte", "comp")
# Octane's blend modes (the Blending Settings node's blendMode enum, from
# qkLiveBridge's comp schema, Octane 2027.1): (label, value). Physical and
# non-spectral ones first, then the SDR-only modes After Effects users know.
BLEND_TABLE = (
    ("Normal", 16), ("Add", 0), ("Subtract", 23), ("Multiply", 14), ("Divide", 30),
    ("Lighten", 10), ("Darken", 4), ("Difference", 5),
    ("Normal (reverse)", 4016), ("Subtract (reverse)", 4023), ("Divide (reverse)", 4030),
    ("Screen", 2021), ("Overlay", 2017), ("Soft Light", 2022), ("Hard Light", 2008),
    ("Color Dodge", 2003), ("Color Burn", 2002), ("Linear Burn", 2011), ("Linear Light", 2013),
    ("Vivid Light", 2024), ("Pin Light", 2019), ("Hard Mix", 2009), ("Exclusion", 2006),
    ("Lighter Color", 2037), ("Darker Color", 2036), ("Hue", 2032), ("Saturation", 2033),
    ("Color", 2034), ("Luminosity", 2035),
    ("Normal (SDR)", 2016), ("Add (SDR)", 2000), ("Subtract (SDR)", 2023), ("Multiply (SDR)", 2014),
    ("Divide (SDR)", 2030), ("Lighten (SDR)", 2010), ("Darken (SDR)", 2004), ("Difference (SDR)", 2005),
)
BLENDS = tuple(b[0] for b in BLEND_TABLE)
BLEND_VALUES = dict(BLEND_TABLE)
P = "NT_OUTPUT_AOV_LAYER_"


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
              opacity=1.0, amount=None, on=True, at=None):
    """A layer on top (or at index `at`); returns its index. amount None:
    the kind's default."""
    _kind(kind)
    amount = default_amount(kind) if amount is None else amount
    layer = {"id": "%sl%d" % (comp["id"], comp.get("next", 1)), "kind": kind,
             "pass": pass_name or "Beauty", "blend": blend_name(blend) or "Normal",
             "opacity": max(0.0, min(1.0, float(opacity))), "amount": float(amount),
             "on": bool(on)}
    comp["next"] = comp.get("next", 1) + 1
    layers = comp["layers"]
    at = len(layers) if at is None else max(0, min(len(layers), at))
    layers.insert(at, layer)
    return at


def new_precomp(comps, comp, inner, at=None):
    """`inner` (a comp of `comps`) as a layer of `comp`; returns its index.
    A comp can't hold itself, nor a comp that holds it."""
    if inner["id"] == comp["id"] or uses(comps, inner, comp["id"]):
        raise ValueError("%s can't go into %s: it would hold itself" % (inner["name"], comp["name"]))
    at = new_layer(comp, "comp", inner["name"], at=at)
    comp["layers"][at]["comp"] = inner["id"]
    return at


def uses(comps, comp, other_id, seen=None):
    """Whether `comp` holds the comp `other_id`, through pre-comps too."""
    seen = set() if seen is None else seen
    if comp["id"] in seen:
        return False
    seen.add(comp["id"])
    by_id = {c["id"]: c for c in comps}
    for layer in comp["layers"]:
        if layer.get("kind") != "comp":
            continue
        if layer.get("comp") == other_id:
            return True
        inner = by_id.get(layer.get("comp"))
        if inner is not None and uses(comps, inner, other_id, seen):
            return True
    return False


def rename_comp(comps, comp, name):
    """A new name, on the pre-comp layers that show it too."""
    comp["name"] = name
    for c in comps:
        for layer in c["layers"]:
            if layer.get("kind") == "comp" and layer.get("comp") == comp["id"]:
                layer["pass"] = name


def update_layer(layer, **values):
    for key in ("kind", "pass", "blend", "opacity", "amount", "on", "file"):
        if values.get(key) is None:
            continue
        v = values[key]
        if key == "kind":
            _kind(v)
        elif key == "blend":
            v = blend_name(v)
            if v is None:
                continue
        elif key == "opacity":
            v = max(0.0, min(1.0, float(v)))
        elif key == "amount":
            v = float(v)
        elif key == "on":
            v = bool(v)
        elif key == "file":
            from . import comp_image
            v = os.path.expanduser(str(v).strip())
            # the image's own size places it pixel for pixel (comp_image)
            layer["size"] = comp_image.image_size(v)
        layer[key] = v


# Octane's own blend modes and pins, once it listed them (comp action:types
# writes out/comp_layers.json); until then the kit's nine modes.
OCTANE = {"blends": [], "pins": {}}


def load_types(path):
    """Reads out/comp_layers.json: Octane's blend modes and each layer
    node's pins. Returns whether there was one."""
    import json as _json
    try:
        with open(path) as f:
            data = _json.load(f)
    except (OSError, ValueError):
        return False
    names = []
    for b in data.get("blends") or ():
        name = str(b.get("name", ""))
        for pre in ("BLEND_MODE_", "BLENDMODE_", "BLEND_"):
            if name.startswith(pre):
                name = name[len(pre):]
                break
        names.append(name.replace("_", " ").title())
    OCTANE["blends"] = names
    OCTANE["pins"] = {str(n.get("nt", ""))[len(P):]: list(n.get("pins") or ()) for n in data.get("nodes") or ()}
    return True


def blend_names():
    return list(BLENDS)


def blend_name(v):
    """A blend mode by name (any case) or its index in blend_names()."""
    names = blend_names()
    text = str(v).strip()
    if text.isdigit():
        i = int(text)
        return names[i] if i < len(names) else None
    for n in names:
        if n.lower() == text.lower().replace("_", " "):
            return n
    return None


def set_pin(layer, pin, value):
    """Any Octane pin of the layer's node by name. Numbers stay numbers,
    true/false booleans; an empty value removes it (Octane's default)."""
    known = OCTANE["pins"].get(_kind(layer["kind"])[2])
    if known and pin not in known:
        raise ValueError("%s has no pin %s (it has %s)" % (_kind(layer["kind"])[1], pin, ", ".join(known)))
    pins = layer.setdefault("pins", {})
    if value is None or str(value).strip() == "":
        pins.pop(pin, None)
        return
    pins[pin] = _typed(value)


def _typed(v):
    if isinstance(v, (bool, int, float)):
        return v
    text = str(v).strip()
    if text.lower() in ("true", "on", "yes"):
        return True
    if text.lower() in ("false", "off", "no"):
        return False
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        return text


def add_effect(layer, kind, amount=None):
    """An effect inside the layer: it changes only this layer, on top of
    its other effects. Returns it."""
    _kind(kind)
    if kind in SOURCES:
        raise ValueError("%s is a layer, not an effect" % kind)
    if layer.get("kind") not in SOURCES:
        raise ValueError("effects go inside a layer that blends (%s), not an adjustment" % ", ".join(SOURCES))
    fx = layer.setdefault("effects", [])
    n = 1 + max([int(e["id"].rsplit("e", 1)[1]) for e in fx] or [0])
    effect = {"id": "%se%d" % (layer["id"], n), "kind": kind, "on": True,
              "amount": default_amount(kind) if amount is None else float(amount)}
    fx.append(effect)
    return effect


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
            lines.extend("        " + x for x in detail_lines(layers[i]))
        from .comp_masks import mattes_of
        for mid, users in sorted(mattes_of(layers).items()):
            lines.append("    %s is the track matte of %s (hidden)" % (mid, ", ".join(users)))
    return lines


def layer_text(i, layer, detail=True):
    label = dict((k[0], k[1]) for k in KINDS)[layer["kind"]]
    if layer["kind"] == "pass":
        text = "%d %s, %s %d%%" % (i + 1, layer["pass"], layer["blend"], round(layer["opacity"] * 100))
    elif layer["kind"] in SOURCES:
        what = os.path.basename(layer.get("file", "")) if layer["kind"] == "image" else label
        if layer["kind"] == "comp":
            what = "%s %s" % (label, layer.get("pass", ""))
        text = "%d %s, %s %d%%" % (i + 1, what or label, layer.get("blend", "Normal"),
                                   round(layer.get("opacity", 1.0) * 100))
    elif _kind(layer["kind"])[3]:
        text = "%d %s %g" % (i + 1, label, layer.get("amount", 0.0))
    else:
        text = "%d %s" % (i + 1, label)
    text += "" if layer.get("on", True) else " (off)"
    if not detail:
        return text
    from .comp_time import keys_text, range_text
    text += range_text(layer) + keys_text(layer)
    m = layer.get("matte")
    if m:
        text += " (track matte %s, %s)" % (m["layer"], m["mode"])
    pins = layer.get("pins") or {}
    if pins:
        text += " {" + ", ".join("%s %s" % (k, pins[k]) for k in sorted(pins)) + "}"
    return text


def detail_lines(layer):
    """The effects and masks under a layer in the panel."""
    from . import comp_masks
    lines = []
    for e in layer.get("effects") or ():
        lines.append("fx " + layer_text(0, e, detail=False)[2:])
    for m in layer.get("masks") or ():
        lines.append("mask " + comp_masks.describe(m))
    return lines


def _pass_id(passes, name):
    """A pass by name: one of Octane's passes now (out/aovs.json), else
    any AOV Octane has (comp_schema.AOVS), rendered or not yet."""
    from . import comp_schema
    for p in passes:
        if str(p.get("name", "")).lower() == str(name).lower():
            return p.get("id")
    a = comp_schema.aov(name)
    return None if a is None else a[2]


def default_amount(kind):
    """The value an adjustment starts with: its pin's Octane default (a
    brightness of 0 is black)."""
    from . import comp_schema
    k = _kind(kind)
    p = comp_schema.pin(k[2], k[3]) if k[3] else None
    return float(p[3]) if p else 0.0


def comps_op(comps, passes, masks_folder=None, size=(1920, 1080)):
    """The service's `comps` op. A pass layer reads its pass by name
    (Octane's list, out/aovs.json); one Octane doesn't have is left out
    and named in the second value. Masks drawn as shapes are written to
    masks_folder at the render size."""
    out, missing = [], []
    for c in comps:
        elems = _comp_elements(c, comps, passes, missing, (masks_folder, size), ())
        out.append({"id": c["id"], "name": c["name"], "on": c.get("on", True), "layers": elems})
    return {"op": "comps", "comps": out}, missing


def _comp_elements(c, comps, passes, missing, masks, inside):
    """A comp's layers as the service's elements, bottom first; a pre-comp
    layer is a layer group of its comp's elements (`inside`: the comps
    being built around this one, which it can't hold)."""
    from . import comp_masks
    masks_folder, size = masks
    elems, kept = [], []
    for layer in c["layers"]:
        e = _element(layer, passes, missing, size)
        if e is None:
            continue
        group = layer["kind"] == "comp"
        if group:
            inner = next((x for x in comps if x["id"] == layer.get("comp")), None)
            if inner is None or inner["id"] in inside + (c["id"],):
                missing.append("comp %s" % layer.get("pass", "?"))
                continue
            kids = _comp_elements(inner, comps, passes, missing, masks, inside + (c["id"],))
            e["children"] = [comp_masks.renamed(x, "@" + layer["id"]) for x in kids]
        fx = [x for x in (_element(f, passes, missing) for f in layer.get("effects") or ()) if x]
        if masks_folder and layer.get("masks"):
            m = comp_masks.mask_element(layer, masks_folder, size)
            if m is not None and "blend" not in e:
                e["_adjmask"] = [m]          # comp_masks.wrap_adjusted
            elif m is not None:
                fx = [m] + fx
        if group:
            # over the group's own layers: effects, then its masks cut all
            e["children"] += [x for x in fx if x["id"] != layer["id"] + "#mask"] + \
                [x for x in fx if x["id"] == layer["id"] + "#mask"]
        elif fx:
            e["children"] = fx
        elems.append(e)
        kept.append(layer)
    comp_masks.track_mattes(elems, kept)
    return comp_masks.wrap_adjusted(elems)


def _element(layer, passes, missing, frame_size=None):
    kind = _kind(layer["kind"])
    e = {"id": layer["id"], "name": layer_text(0, layer, detail=False)[2:], "nt": P + kind[2],
         "on": layer.get("on", True), "pins": dict(layer.get("pins") or {})}
    if layer["kind"] == "pass":
        pid = _pass_id(passes, layer["pass"])
        if pid is None:
            missing.append(layer["pass"])
            return None
        e["pins"]["input"] = pid
    if layer["kind"] == "image":
        from . import comp_image
        e["imageFile"] = layer.get("file", "")
        e["uvMatrix"] = comp_image.uv_matrix(layer, frame_size or (1920, 1080), layer.get("size"))
    if layer["kind"] == "curve":
        from . import comp_looks
        e["pins"], e["curve"] = comp_looks.split_curve(
            e["pins"], [k[len("pin_"):] for k in layer.get("keys") or () if k.startswith("pin_")])
    if layer["kind"] == "lut":
        e["file"] = layer.get("file", "")
        # without a file there is nothing to apply
        e["on"] = e["on"] and bool(e["file"])
    if layer["kind"] == "ociolook":
        e["ocioLook"] = layer.get("ocio", "")
        e["on"] = e["on"] and bool(e["ocioLook"])
    if layer["kind"] == "cryptomatte":
        # the type always goes along: the service turns on the Cryptomatte
        # pass a comp reads by it (a layer with nothing picked yet left it
        # off, and Show Cryptomatte Pass stayed on Beauty)
        from . import comp_masks
        e["pins"]["cryptomatteType"] = comp_masks.crypto_type(layer)
    if layer["kind"] in SOURCES:
        e["blendName"] = layer.get("blend", "Normal")
        # Octane's own number: the service's name lookup found no constants
        # (Add looked like Normal, Leo 2026-12-10)
        e["blend"] = BLEND_VALUES.get(e["blendName"], 16)
        e["opacity"] = layer.get("opacity", 1.0)
        if layer.get("keys") and "opacity" in layer["keys"]:
            e["opAnimated"] = True
    elif kind[3] and "amount" in layer:
        e["pins"][kind[3]] = layer["amount"]
    return e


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

    def text(self, camera):
        """The scene's comps as kept (the render camera's tag), or None
        when there is no scene to ask (no camera, no tags)."""
        if camera is None or self.tag_get is None:
            return None
        return self.tag_get(camera, TAG) or ""

    def load(self, camera):
        """The scene's comps: an empty scene has none (Leo, 2026-12-11:
        a new scene showed comps of earlier sessions), nor one without a
        render camera (2026-12-15). The file is read only outside Operandi
        (no tags to ask)."""
        text = self.text(camera)
        if text is not None:
            return decode(text)
        if self.tag_get is not None:
            return []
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
