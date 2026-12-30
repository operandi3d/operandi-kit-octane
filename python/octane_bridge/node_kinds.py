# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Octane's texture nodes as kit node kinds, made from Octane's own list.

`python3 python/octane_bridge/node_kinds.py <node_catalog.json>` (the file Kits >
Octane > Read Node Types makes) writes octane_textures.json: per node its pins' names,
types and defaults, as Octane reported them. `load()` turns that into the
entries materials.NODE_KINDS adds to its own; run `python3 -m
octane_bridge.materials` after it, for kit.toml.

How a pin becomes values of the layer:

- texture pin: a colour or a number, and a port. A pin Octane leaves empty
  by default ignores a plain value, so its colour goes out as an RGB node.
- transform pin: position, rotation and scale factor per axis, as an item
  has them, sent as one matrix.
- projection pin: a choice; anything but Octane's default is a node.
- vector pin: one number per component.
- enum pin: a choice of Octane's own option names.

Only values that differ from Octane's default are sent.
"""
import json
import math
import os
import re

FILE = os.path.join(os.path.dirname(__file__), "octane_textures.json")

# Submenu -> node types (NT_TEX_...), in menu order.
GROUPS = [
    # the hand-made Image node's further pins (materials.py), no entry of its own
    (None, ["IMAGE"]),
    ("Noise", ["NOISE", "FRACTAL_NOISE", "FBM_NOISE", "FBM_FLOW_NOISE", "FRACTAL_FLOW_NOISE",
               "TURBULENCE", "RGFRACTAL", "CELLNOISE", "C4D_NOISE", "VORONOI_SMOOTH_CONTOURS",
               "MARBLE", "WOODGRAIN", "VOLUME_CLOUD"]),
    ("Pattern", ["CHECKS", "TILE_PATTERNS", "STRIPES", "WAVE_PATTERN", "SINEWAVE", "SAWWAVE",
                 "TRIANGLEWAVE", "HALFTONE", "SCRATCHES", "FLAKES", "HAGELSLAG", "CHAINMAIL",
                 "COLOR_SQUARES", "CIRCLE_SPIRAL", "FAN_SPIRAL", "SINE_WAVE_FAN", "GLOWING_CIRCLE",
                 "MOIRE_MOSAIC", "PIXEL_FLOW", "FRACTAL", "ROT_FRACTAL", "MANDELBULB", "TRIPPER",
                 "PROCEDURAL_EFFECTS", "MATRIX", "DIGITS", "STAR_FIELD", "SNOW", "RAIN_BUMP",
                 "IRIDESCENT", "GRADIENT_GENERATOR"]),
    ("Field", ["FIELD_PLANAR", "FIELD_SPHERICAL", "FIELD_ANGULAR"]),
    ("Geometry", ["DIRT", "CURVATURE", "FALLOFF", "NORMAL", "POSITION", "SAMPLE_POSITION",
                  "RAY_DIRECTION", "RELATIVE_DISTANCE", "Z_DEPTH", "SIDE", "UV", "TRANSFORMED_UV", "W",
                  "DPDU", "DPDV", "INSTANCE_RANGE", "INSTANCE_HIGHLIGHT", "RANDOMCOLOR",
                  "OBJECT_LAYER_COLOR", "COLOUR_VERTEXATTRIBUTE", "FLOAT_VERTEXATTRIBUTE"]),
    ("Image", ["FLOATIMAGE", "ALPHAIMAGE"]),
    ("Mapping", ["TRIPLANAR", "CHAOS", "UVW_TRANSFORM"]),
    ("Colour", ["GRADIENT", "COLORCORRECTION", "JITTERED_COLOR_CORRECTION", "IMAGE_ADJUSTMENT",
                "COLOR_KEY", "COLOR_SPACE_CONVERSION", "CHANNEL_INVERT", "CHANNEL_MAP",
                "CHANNEL_MERGE", "CHANNEL_PICK", "GAUSSIANSPECTRUM", "FLOATS_TO_COLOR"]),
    ("Math", ["ADD", "SUBTRACT", "COSINEMIX", "CLAMP", "RANGE", "COMPARE", "MATH_BINARY",
              "MATH_UNARY", "RANDOM_MAP", "RAY_SWITCH", "SPOTLIGHT"]),
]

PROJECTIONS = [("Mesh UV", "NT_PROJ_UVW"), ("XYZ to UVW", "NT_PROJ_LINEAR"), ("Box", "NT_PROJ_BOX"),
               ("Triplanar", "NT_PROJ_TRIPLANAR"), ("Spherical", "NT_PROJ_SPHERICAL"),
               ("Cylindrical", "NT_PROJ_CYLINDRICAL"), ("Perspective", "NT_PROJ_PERSPECTIVE"),
               ("Instance Position", "NT_PROJ_INSTANCE_POSITION")]

IMAGES = ("NT_TEX_FLOATIMAGE", "NT_TEX_ALPHAIMAGE")
# Pins no layer value can stand for: colour space (Octane's default stays).
SKIPPED = ("PT_OCIO_COLOR_SPACE",)
AXES = "XYZW"
MAX_COUNT = 1000    # Operandi's own upper limit of a `count` without a max


def _camel(nt):
    head, *rest = nt[len("NT_TEX_"):].lower().split("_")
    return head + "".join(r.capitalize() for r in rest)


def kind_name(nt):
    return _camel(nt) + "Texture"


def _title(label):
    return " ".join(w[:1].upper() + w[1:] for w in label.split())


def _round(v):
    if isinstance(v, list):
        return [_round(x) for x in v]
    return round(v, 4) if isinstance(v, float) else v


def _options(info):
    """[[name, Octane's value]] of an enum pin. Octane groups long lists
    ("Functions|Add"); the group is kept only where a name needs it."""
    names = info["entryLabels"]
    short = [n.rpartition("|")[2] for n in names]
    return [[s if short.count(s) == 1 else n.replace("|", ": "), v]
            for n, s, v in zip(names, short, info["entryValues"])]


def extract(catalog):
    """The part of a node catalog the kit ships."""
    by = {n["nt"]: n for n in catalog["nodes"]}
    out = []
    for group, names in GROUPS:
        for short in names:
            node = by["NT_TEX_" + short]
            pins = []
            for p in node["pins"]:
                pin = {k: _round(p[k]) for k in ("name", "label", "type", "node", "dims", "default")
                       if p.get(k) is not None}
                if pin["type"] == "PT_TRANSFORM":
                    pin.pop("default", None)
                elif pin["type"] == "PT_ENUM":
                    pin["options"] = _options(p["info"])
                pins.append(pin)
            out.append({"nt": node["nt"], "label": node["name"], "group": group, "pins": pins})
    return {"service": catalog.get("service"), "nodes": out}


def _field(key, label, kind, default, pin, role, port=None, choices=None, octane=None, **more):
    return dict({"key": key, "label": label, "kind": kind, "default": default, "choices": choices,
                 "hint": None, "port": port, "pin": pin, "role": role, "octane": octane}, **more)


def _transform_fields(pin, key, label, dims, metres):
    """Position, Rotation and Scale Factor per axis, named and measured as
    an item's (Leo, 2026-12-29). `metres`: the texture lies in the scene's
    space; one in UV space moves by parts of the UV square, a plain number.
    Every label names its axis: Operandi tells a layer's rows apart by it."""
    axes = "XY" if dims == 2 else "XYZ"

    def f(what, title, kind, default, axis):
        return _field("%s_%s%s" % (key, what, axis), "%s%s %s" % (label, title, axis), kind, default,
                      pin, "transform", part=what + axis)
    out = [f("position", "Position", "distance" if metres else "number", 0.0, a) for a in axes]
    # flat textures turn about one axis only
    out += [f("rotation", "Rotation", "angle", 0.0, a) for a in ("Z" if dims == 2 else axes)]
    return out + [f("scale", "Scale Factor", "number", 1.0, a) for a in axes]


def _number_kind(value, whole):
    return ("count", int(value)) if whole and value >= 0 else ("number", float(value))


def fields_of(node, texture):
    """The layer values of one extracted node (`texture`: the port type)."""
    transforms = sum(p["type"] == "PT_TRANSFORM" for p in node["pins"])
    metres = any(p.get("node") == "NT_PROJ_LINEAR" for p in node["pins"])
    fields, placed = [], []
    for p in node["pins"]:
        name, kind, label = p["name"], p["type"], _title(p["label"])
        key = re.sub(r"\W", "_", name)
        default = p.get("default")
        if kind in SKIPPED:
            continue
        if kind == "PT_TEXTURE":
            if p.get("node") == "NT_TEX_FLOAT":
                fields.append(_field(key, label, "number", float(default[0]), name, "value",
                                     texture, octane=float(default[0])))
            else:
                colour = [float(c) for c in default[:3]]
                role = "colour" if p.get("node") in ("NT_TEX_RGB", "NT_TEX_RGBA") else "bare"
                fields.append(_field(key, label, "color", colour, name, role, texture, octane=colour))
        elif kind == "PT_TRANSFORM":
            prefix = "" if transforms == 1 else re.sub(r" ?Transform$", "", label) + " "
            placed += _transform_fields(name, key, prefix, p.get("dims"), metres)
        elif kind == "PT_PROJECTION":
            at = [nt for _, nt in PROJECTIONS].index(p["node"])
            fields.append(_field(key, label, "choice", at, name, "projection",
                                 choices=PROJECTIONS, octane=p["node"]))
        elif kind == "PT_ENUM":
            choices = [tuple(o) for o in p["options"]]
            at = [v for _, v in choices].index(default)
            fields.append(_field(key, label, "choice", at, name, "value", choices=choices, octane=default))
        elif kind in ("PT_FLOAT", "PT_INT"):
            whole = kind != "PT_FLOAT"
            if isinstance(default, list):
                for i, v in enumerate(default):
                    k, d = _number_kind(v, whole)
                    fields.append(_field("%s_%s" % (key, AXES[i].lower()), "%s %s" % (label, AXES[i]), k, d,
                                         name, "vector", octane=default, part=i))
            else:
                k, d = _number_kind(default, whole)
                fields.append(_field(key, label, k, d, name, "value", octane=default))
        elif kind == "PT_BOOL":
            fields.append(_field(key, label, "check", bool(default), name, "value", octane=bool(default)))
        elif kind == "PT_STRING":
            fields.append(_field(key, label, "text", default or "", name, "value", octane=default or ""))
        else:
            raise ValueError("%s: no layer value for a %s pin (%s)" % (node["nt"], kind, name))
    fields += placed        # together, under the node's own values
    for f in fields:
        if f["kind"] == "count":
            f["max"] = 1000000 if "seed" in f["key"].lower() or f["default"] > MAX_COUNT else MAX_COUNT
    if node["nt"] in IMAGES:
        fields.insert(0, _field("filename", "Image", "text", "", "filename", "value", octane=""))
    return fields


def load(texture):
    """{kind name: spec} for every node in octane_textures.json."""
    with open(FILE) as f:
        doc = json.load(f)
    return {kind_name(n["nt"]): {"label": "Octane " + _title(n["label"]), "nt": n["nt"],
                                 "group": n["group"], "fields": fields_of(n, texture)}
            for n in doc["nodes"] if n["group"]}


def image_fields(texture):
    """The RGB image's pins besides those materials.py describes itself."""
    with open(FILE) as f:
        doc = json.load(f)
    node = next(n for n in doc["nodes"] if n["nt"] == "NT_TEX_IMAGE")
    return [f for f in fields_of(node, texture) if f["key"] != "gamma"]


# --------------------------------------------------- a layer's values -> tree


def _num(v, default):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return default
    return v if math.isfinite(v) else default


def matrix(parts):
    """Octane's 3x4 matrix (row major): scale, then rotation about X, Y and
    Z (radians, as Operandi keeps angles), then position. None for the
    identity."""
    s = [parts.get("scale" + a, 1.0) for a in "XYZ"]
    angles = [parts.get("rotation" + a, 0.0) for a in "XYZ"]
    cx, cy, cz = map(math.cos, angles)
    sx, sy, sz = map(math.sin, angles)
    rot = [[cy * cz, sx * sy * cz - cx * sz, cx * sy * cz + sx * sz],
           [cy * sz, sx * sy * sz + cx * cz, cx * sy * sz - sx * cz],
           [-sy, sx * cy, cx * cy]]
    m = [[round(rot[r][c] * s[c], 9) for c in range(3)] + [parts.get("position" + "XYZ"[r], 0.0)]
         for r in range(3)]
    same = all(m[r][c] == (1.0 if r == c else 0.0) for r in range(3) for c in range(4))
    return None if same else m


def _node(nt, **values):
    return {"cm": nt, "nt": nt, "values": values, "links": {}}


def _plain(f, v):
    """Layer value `v` of field `f` as Octane takes it."""
    kind = f["kind"]
    if kind == "check":
        return bool(v)
    if kind == "text":
        return str(v or "")
    if kind == "color":
        if isinstance(v, (list, tuple)) and len(v) == 3:
            return [_num(x, d) for x, d in zip(v, f["default"])]
        return list(f["default"])
    if kind == "choice":
        try:
            return f["choices"][int(v)][1]
        except (IndexError, TypeError, ValueError):
            return f["choices"][f["default"]][1]
    if kind == "count":
        return int(_num(v, f["default"]))
    return _num(v, f["default"])


def tree_values(spec, values):
    """(values, links) of the node tree for a layer's `values`: what differs
    from Octane's own defaults, by Octane's pin names."""
    out, links, transforms, vectors = {}, {}, {}, {}
    for f in spec["fields"]:
        v = _plain(f, values.get(f["key"], f["default"]))
        pin, role = f["pin"], f["role"]
        if role == "transform":
            transforms.setdefault(pin, {})[f["part"]] = v
        elif role == "vector":
            vectors.setdefault(pin, (f["octane"], []))[1].append(v)
        elif v == f["octane"]:
            continue
        elif role == "projection":
            links[pin] = _node(v)
        elif role == "bare":
            links[pin] = _node("NT_TEX_RGB", value=v)
        else:
            out[pin] = v
    for pin, (octane, v) in vectors.items():
        if v != octane:
            out[pin] = v
    for pin, parts in transforms.items():
        m = matrix(parts)
        if m:
            out[pin] = m
    return out, links


def hand_made(fields):
    """Fields written by hand in materials.NODE_KINDS, for tree_values: their
    keys are Octane's pin names and they always go out (except empty text)."""
    return [dict(f, pin=f["key"], role="bare" if f["kind"] == "color" and f["port"] else "value",
                 octane="" if f["kind"] == "text" else None) for f in fields]


def write(catalog_path, path=FILE):
    with open(catalog_path) as f:
        doc = extract(json.load(f))
    with open(path, "w") as f:
        f.write("{\"service\": %s, \"nodes\": [\n" % json.dumps(doc["service"]))
        f.write(",\n".join(json.dumps(n, sort_keys=True) for n in doc["nodes"]))
        f.write("\n]}\n")


if __name__ == "__main__":
    import sys
    write(sys.argv[1])
