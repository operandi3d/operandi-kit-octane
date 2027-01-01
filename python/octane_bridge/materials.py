# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Octane materials in Operandi's Shader Tree (kit API 3 `[[material]]`).

Each Octane material type is a kit material kind: a Material layer in the
Shader Tree, with Material Groups and their masks, Enable, Opacity and
order working as for Operandi's own materials. The kind's values are
Octane's pins of that material (the keys are the pin names, as in the
scenes of Octane's plug-in for the reference, so a converted plug-in
material keeps its values).

The layer system works as in qkLiveBridge's Shader Tree stacks: texture
layers above the material feed its pins. Operandi evaluates them into the
material's principled values (`materials[tag]` in the snapshot), and here

- an image or a procedural on Diffuse Color (albedo_tex, albedo_osl) goes
  onto the material's colour pin (albedo, diffuse, transmission ...),
- one on Roughness onto roughness, Bump and Normal maps onto bump and
  normal,
- a plain colour the layers above set (the evaluated albedo differs from
  the kind's stand-in colour) replaces the colour value.

Otherwise the colour is the layer's own colour value (a colour field).

Octane nodes on the material board (Operandi's node graph, #1412):
`NODE_KINDS` are kit node kinds (`output = "octane_bridge.texture"`), Shader
Tree items that don't shade. Their output wires into the texture pins of
other kit layers in the same Material Group (fields with a `port`). A
material with wired pins is sent to Octane as a node tree built from those
wires (`material_op`, the snapshot's `links`).

Beyond the few written here, the node kinds come from Octane's own node list
(node_kinds.py, octane_textures.json).

`KINDS` and `NODE_KINDS` are the one place the kinds are described:
kit.toml's `[[material]]` tables are made from them (`python3 -m
octane_bridge.materials` in python/, checked by a test).
"""

from . import node_kinds

KIT = "octane_bridge"

BRDF = [("Octane", 0), ("Beckmann", 1), ("GGX", 2), ("GGX (energy preserving)", 6), ("STD", 7)]
BRDF_WARD = BRDF[:3] + [("Ward", 3)] + BRDF[3:]
DIFFUSE_BRDF = [("Octane", 0), ("Lambertian", 1), ("Oren-Nayar", 2), ("Oren-Nayar (energy preserving)", 3)]
TRANSMISSION_TYPE = [("Specular", 0), ("Diffuse", 1), ("Thin wall", 2), ("Thin wall diffuse", 3)]
METALLIC_MODE = [("Artistic", 0), ("IOR", 1), ("RGB IOR", 2), ("Artist-friendly fresnel", 3)]
SHEEN_BRDF = [("Sheen", 10), ("Fuzz", 19)]
TOON_LIGHT = [("Toon lights", 0), ("Camera light", 1)]
DISPERSION = [("Abbe number", 1), ("Cauchy formula", 2)]

ROUGH = 0.0632  # Octane's default roughness

# The kit port type every Octane texture pin and texture node output uses
# (Operandi NG-21b: a kit type connects only to itself).
TEXTURE = KIT + ".texture"

# Material values that are Octane texture pins and take a wired node.
TEXTURE_PINS = ("color", "roughness", "metallic", "specular", "opacity",
                "transmission", "sheen", "coating")


def _f(key, label, kind, default, choices=None, hint=None, port=None):
    if port is None and key in TEXTURE_PINS and kind in ("color", "percent"):
        port = TEXTURE
    return {"key": key, "label": label, "kind": kind, "default": default,
            "choices": choices, "hint": hint, "port": port}


def _pin(key, label, kind, default, hint=None):
    """A node's texture pin: a value of its own, and a port."""
    return _f(key, label, kind, default, hint=hint, port=TEXTURE)


def _colour(label, default):
    """The colour value: one colour field (Operandi's `color` kind for kit
    materials)."""
    return [_f("color", label, "color", list(default))]


def _rgb(values, default):
    """The layer's colour: its `color` value, or the three percent values
    `color_r/g/b` of layers made before the colour field, or `default`."""
    c = values.get("color")
    try:
        if isinstance(c, (list, tuple)) and len(c) == 3:
            return [float(x) for x in c]
        if any(k in values for k in ("color_r", "color_g", "color_b")):
            return [float(values.get("color_" + ch, d)) for ch, d in zip("rgb", default)]
    except (TypeError, ValueError):
        pass
    return [float(x) for x in default]


def _common():
    return [_f("opacity", "Opacity", "percent", 1.0),
            _f("bumpHeight", "Bump Height", "number", 0.01),
            _f("smooth", "Smooth Normals", "check", True)]


def _film():
    return [_f("filmwidth", "Film Width", "percent", 0.0),
            _f("filmIor", "Film IOR", "number", 1.45)]


def _sheen(default_rough=0.2):
    return [_f("sheen", "Sheen", "percent", 0.0),
            _f("sheenRoughness", "Sheen Roughness", "percent", default_rough),
            _f("sheenBrdf", "Sheen BRDF", "choice", 0, SHEEN_BRDF)]


KINDS = {
    "universal": {
        "label": "Octane Universal", "nt": "NT_MAT_UNIVERSAL", "pin": "albedo",
        "color": [0.7, 0.7, 0.7],
        "fields": _colour("Albedo", [0.7, 0.7, 0.7]) + [
            _f("metallic", "Metallic", "percent", 0.0),
            _f("specular", "Specular", "percent", 1.0),
            _f("roughness", "Roughness", "percent", ROUGH),
            _f("brdf", "BRDF Model", "choice", 0, BRDF),
            _f("diffuseBrdf", "Diffuse BRDF", "choice", 0, DIFFUSE_BRDF),
            _f("edgeTint", "Edge Tint", "percent", 0.0),
            _f("metallicMode", "Metallic Reflection", "choice", 0, METALLIC_MODE),
            _f("ior", "IOR", "number", 1.5),
            _f("transmission", "Transmission", "percent", 0.0),
            _f("transmissionType", "Transmission Type", "choice", 0, TRANSMISSION_TYPE),
            _f("dispersion_coefficient_B", "Dispersion", "number", 0.0),
            _f("dispersionMode", "Dispersion Mode", "choice", 0, DISPERSION),
            _f("coating", "Coating", "percent", 0.0),
            _f("coatingRoughness", "Coating Roughness", "percent", ROUGH),
            _f("coatingIor", "Coating IOR", "number", 1.5),
        ] + _film() + _sheen() + [
            _f("fake_shadows", "Fake Shadows", "check", False),
            _f("hasCaustics", "Allow Caustics", "check", False),
        ] + _common(),
    },
    "diffuse": {
        "label": "Octane Diffuse", "nt": "NT_MAT_DIFFUSE", "pin": "diffuse",
        "color": [0.7, 0.7, 0.7],
        "fields": _colour("Diffuse", [0.7, 0.7, 0.7]) + [
            _f("roughness", "Roughness", "percent", 0.0),
            _f("diffuseBrdf", "Diffuse BRDF", "choice", 0, DIFFUSE_BRDF),
            _f("shadowCatcher", "Shadow Catcher", "check", False),
        ] + _common(),
    },
    "glossy": {
        "label": "Octane Glossy", "nt": "NT_MAT_GLOSSY", "pin": "diffuse",
        "color": [0.7, 0.7, 0.7],
        "fields": _colour("Diffuse", [0.7, 0.7, 0.7]) + [
            _f("specular", "Specular", "percent", 1.0),
            _f("roughness", "Roughness", "percent", ROUGH),
            _f("brdf", "BRDF Model", "choice", 0, BRDF_WARD),
            _f("diffuseBrdf", "Diffuse BRDF", "choice", 0, DIFFUSE_BRDF),
            _f("ior", "IOR", "number", 1.3),
        ] + _film() + _sheen() + [
            _f("hasCaustics", "Allow Caustics", "check", False),
        ] + _common(),
    },
    "specular": {
        "label": "Octane Specular", "nt": "NT_MAT_SPECULAR", "pin": "transmission",
        "color": [1.0, 1.0, 1.0],
        "fields": _colour("Transmission", [1.0, 1.0, 1.0]) + [
            _f("reflection", "Reflection", "percent", 1.0),
            _f("roughness", "Roughness", "percent", 0.0),
            _f("brdf", "BRDF Model", "choice", 0, BRDF),
            _f("ior", "IOR", "number", 1.5),
            _f("dispersion_coefficient_B", "Dispersion", "number", 0.0),
            _f("dispersionMode", "Dispersion Mode", "choice", 0, DISPERSION),
        ] + _film() + [
            _f("fake_shadows", "Fake Shadows", "check", False),
            _f("thinWall", "Thin Wall", "check", False),
            _f("refractionAlpha", "Affect Alpha", "check", False),
            _f("hasCaustics", "Allow Caustics", "check", True),
        ] + _common(),
    },
    "metallic": {
        "label": "Octane Metallic", "nt": "NT_MAT_METAL", "pin": "specular",
        "color": [0.7, 0.7, 0.7],
        "fields": _colour("Diffuse", [0.7, 0.7, 0.7]) + [
            _f("roughness", "Roughness", "percent", ROUGH),
            _f("brdf", "BRDF Model", "choice", 0, BRDF_WARD),
            _f("edgeTint", "Edge Tint", "percent", 0.0),
            _f("metallicMode", "Metallic Reflection", "choice", 0, METALLIC_MODE),
            _f("ior", "IOR", "number", 1.1),
        ] + _film() + _sheen() + [
            _f("hasCaustics", "Allow Caustics", "check", False),
        ] + _common(),
    },
    "toon": {
        "label": "Octane Toon", "nt": "NT_MAT_TOON", "pin": "diffuse",
        "color": [0.7, 0.7, 0.7],
        "fields": _colour("Diffuse", [0.7, 0.7, 0.7]) + [
            _f("specular", "Specular", "percent", 0.0),
            _f("roughness", "Roughness", "percent", 0.0),
            _f("toonLightMode", "Toon Light Mode", "choice", 0, TOON_LIGHT),
            _f("width", "Outline Width", "number", 0.3),
        ] + _common(),
    },
    "nodes": {
        "label": "Octane Node Tree", "nt": None, "pin": None,
        "color": [0.6, 0.6, 0.6],
        "fields": [
            _f("tree", "Node Tree", "text", "",
               hint="The Octane node graph as JSON, format 1 or 2 (node_graph.py; from a converted Modo scene, or Copy Node Tree)."),
        ],
    },
}


# -- Shading Models -----------------------------------------------------------
#
# The same Octane materials as choices of an ordinary Material's Shading
# Model (`[[material]]` with `renderer`, operandi #3138). The Material keeps
# its rows, textures and masks; what Octane has beyond them are fields of
# the model, and Material rows that don't reach Octane are hidden.

RENDERER = KIT + ".octane"
# Values of a kind that come from the Material itself.
FROM_MATERIAL = ("color", "metallic", "specular", "roughness", "ior", "transmission", "opacity",
                 "bumpHeight", "smooth")
# Octane pins whose name is a Material channel: the field needs another key.
RENAMED = {"sheen": "octane_sheen"}
# The Material row a field sits under; the others follow Shading Model.
_UNDER = {"Refractive Index": ("transmissionType", "dispersion_coefficient_B", "dispersionMode",
                               "fake_shadows", "thinWall", "refractionAlpha"),
          "Roughness": ("brdf", "diffuseBrdf", "edgeTint", "metallicMode", "ior", "coating",
                        "coatingRoughness", "coatingIor", "filmwidth", "filmIor", "sheen",
                        "sheenRoughness", "sheenBrdf", "reflection")}
_NEVER_SENT = (
    "Diffuse Roughness", "Anisotropy", "Clearcoat Amount", "Clearcoat Roughness", "Clearcoat Bump",
    "Coat Color", "Coat IOR", "Coat Darkening", "Coat Anisotropy", "Sheen", "Sheen Tint",
    "Sheen Color", "Sheen Roughness", "Flatness", "Thin Film", "Thin Film Thickness",
    "Thin Film IOR", "Absorption Distance", "Transmission Scatter", "Scatter Anisotropy",
    "Thin Walled", "Dispersion", "Abbe Number", "Subsurface Color", "Subsurface Amount",
    "Subsurface Distance", "Albedo from Diffuse", "Subsurface Albedo")
_GLASS = ("Transparent Color", "Transparent Amount", "Refraction Roughness")
_GLOW = ("Luminous Color", "Luminous Intensity")
# {kind: the other Material rows its Octane material has no use for}
_UNUSED = {
    "universal": (),
    "diffuse": _GLASS + ("Metallic", "Specular Amount", "Refractive Index"),
    "glossy": _GLASS + _GLOW + ("Metallic",),
    "specular": _GLASS + _GLOW + ("Metallic", "Specular Amount"),
    "metallic": _GLASS + _GLOW + ("Metallic", "Specular Amount", "Refractive Index"),
    "toon": _GLASS + _GLOW + ("Metallic", "Refractive Index"),
}
OWN_IOR = ("metallic",)     # its index isn't the one of glass
GLOWS = ("universal", "diffuse")


def _model(name):
    spec = KINDS[name]
    fields = []
    for f in spec["fields"]:
        if f["key"] in FROM_MATERIAL and not (f["key"] == "ior" and name in OWN_IOR):
            continue
        under = next((row for row, keys in _UNDER.items() if f["key"] in keys), None)
        if under in _UNUSED[name]:
            under = "Roughness"
        if f["key"] == "toonLightMode":
            f = dict(f, default=1)      # Octane's own start is black without a toon light
        fields.append(dict(f, key=RENAMED.get(f["key"], f["key"]), pin=f["key"], port=None, after=under))
    return {"label": spec["label"], "nt": spec["nt"], "pin": spec["pin"], "color": spec["color"],
            "kind": name, "fields": fields, "unused": _NEVER_SENT + _UNUSED[name]}


# {"universalModel": ...}: the names of KINDS are taken by the layers.
MODELS = {name + "Model": _model(name) for name in _UNUSED}


# Octane texture nodes as Shader Tree items (kit node kinds). Pin names are
# the ones the service already drives (Mix: texture1/texture2/amount,
# tested 20.11.; Image: the filename attribute and gamma).
NODE_KINDS = {
    "imageTexture": {
        "label": "Octane Image Texture", "nt": "NT_TEX_IMAGE",
        "fields": [
            _f("filename", "Image", "text", "", hint="The picture file."),
            _f("gamma", "Gamma", "number", 2.2),
        ],
    },
    "rgbColor": {
        "label": "Octane RGB Color", "nt": "NT_TEX_RGB",
        "fields": [_f("value", "Color", "color", [0.7, 0.7, 0.7])],
    },
    "floatValue": {
        "label": "Octane Float", "nt": "NT_TEX_FLOAT",
        "fields": [_f("value", "Value", "number", 0.5)],
    },
    "mixTexture": {
        "label": "Octane Mix Texture", "nt": "NT_TEX_MIX",
        "fields": [
            _pin("amount", "Amount", "percent", 0.5),
            _pin("texture1", "First", "color", [0.0, 0.0, 0.0]),
            _pin("texture2", "Second", "color", [1.0, 1.0, 1.0]),
        ],
    },
    "multiplyTexture": {
        "label": "Octane Multiply Texture", "nt": "NT_TEX_MULTIPLY",
        "fields": [
            _pin("texture1", "First", "color", [1.0, 1.0, 1.0]),
            _pin("texture2", "Second", "color", [1.0, 1.0, 1.0]),
        ],
    },
    "invertTexture": {
        "label": "Octane Invert Texture", "nt": "NT_TEX_INVERT",
        "fields": [_pin("texture", "Texture", "color", [0.0, 0.0, 0.0])],
    },
}
for _spec in NODE_KINDS.values():
    _spec["fields"] = node_kinds.hand_made(_spec["fields"])
NODE_KINDS["imageTexture"]["fields"] += node_kinds.image_fields(TEXTURE)
# Noise, patterns, colour, maths ...: made from Octane's own node list.
NODE_KINDS.update(node_kinds.load(TEXTURE))


def _name_of(layer):
    if not isinstance(layer, dict) or layer.get("kit") != KIT:
        return None
    return str(layer.get("kind", "")).partition(".")[2]


def kind_of(layer):
    """'universal' ... for one of this kit's material layers, else None."""
    name = _name_of(layer)
    return name if name in KINDS else None


def model_of(layer):
    """'universalModel' ... for a Material with one of this kit's Shading
    Models, else None."""
    name = _name_of(layer)
    return name if name in MODELS else None


def surface_layer(mat, layer):
    """What shades a tag: a Shading Model is the one the surface ends up
    with (the snapshot's `shader`), a kit's layer the topmost one (`layer`,
    from `kit_layer`, which also finds Materials with a Shading Model that
    others cover). None for Operandi's own, also where two Materials mix."""
    if layer and not model_of(layer):
        return layer
    shader = mat.get("shader") or {}
    if shader.get("mixed") or not str(shader.get("kind", "")).startswith(KIT + "."):
        return None
    return dict(shader, kit=KIT)


def node_kind_of(layer):
    """'imageTexture' ... for one of this kit's node layers, else None."""
    name = _name_of(layer)
    return name if name in NODE_KINDS else None


def node_tree(layer_id, layers, _seen=()):
    """The format-1 tree of kit node layer `layer_id` and the nodes wired
    into it (`layers`: the snapshot's kit_layers), or None when it isn't
    one of this kit's nodes, is switched off or loops."""
    layer = layers.get(str(layer_id))
    name = node_kind_of(layer)
    if name is None or not layer.get("enabled", True) or str(layer_id) in _seen:
        return None
    spec = NODE_KINDS[name]
    values, links = node_kinds.tree_values(spec, dict(layer.get("values") or {}))
    tree = {"cm": spec["nt"], "nt": spec["nt"], "label": layer.get("name") or spec["label"],
            "values": values, "links": links}
    pins = {f["key"]: f["pin"] for f in spec["fields"]}
    for key, src in sorted((layer.get("links") or {}).items()):
        pin = pins.get(key, key)
        sub = node_tree(src, layers, _seen + (str(layer_id),))
        if sub is not None:
            tree["values"].pop(pin, None)
            tree["links"][pin] = sub
    return tree


# Octane's info channel "Diffuse Filter": a surface's own colour, without
# light, shading, noise or tone mapping (pages.CHOICES["infoType"]).
SOLO_CHANNEL = 20


def reaches(layer_id, node_id, layers, _seen=()):
    """Whether node `node_id` is wired into layer `layer_id`, directly or
    through other nodes."""
    if str(layer_id) == str(node_id):
        return True
    if str(layer_id) in _seen:
        return False
    links = (layers.get(str(layer_id)) or {}).get("links") or {}
    return any(reaches(src, node_id, layers, _seen + (str(layer_id),)) for src in links.values())


def solo_op(tag, tree):
    """The material op of Solo Node: `tag` shows only the texture `tree`."""
    from . import ops, plugin
    top = {"cm": "NT_MAT_DIFFUSE", "nt": "NT_MAT_DIFFUSE", "label": "Solo Node",
           "values": {}, "links": {KINDS["diffuse"]["pin"]: tree}}
    return {"op": "material", "tag": ops.pin_name(tag), "kind": "tree", "tree": top,
            "sig": plugin._sig(top)}


def _wired_tree(name, spec, op, layer, layers):
    """A material whose pins take kit nodes, as a node tree (format 1)."""
    values = dict(op["values"])
    values[spec["pin"]] = op["albedo"]
    tree = {"cm": spec["nt"], "nt": spec["nt"], "label": layer.get("name") or spec["label"],
            "values": values, "links": {}}
    for key, src in sorted((layer.get("links") or {}).items()):
        sub = node_tree(src, layers)
        if sub is None:
            continue
        pin = spec["pin"] if key == "color" else PIN_NAMES.get((spec["nt"], key), key)
        tree["values"].pop(pin, None)
        tree["links"][pin] = sub
    return tree if tree["links"] else None


def _value(field, v):
    """A layer value as Octane takes it (a choice index -> Octane's number)."""
    if field["kind"] == "choice":
        try:
            return field["choices"][int(v)][1]
        except (IndexError, TypeError, ValueError):
            return field["choices"][0][1]
    if field["kind"] == "check":
        return bool(v)
    try:
        return float(v)
    except (TypeError, ValueError):
        return float(field["default"])


def _differs(a, b, eps=1e-4):
    try:
        return any(abs(float(x) - float(y)) > eps for x, y in zip(a, b))
    except (TypeError, ValueError):
        return False


# Values whose Octane pin has another name than their key, by node type.
PIN_NAMES = {("NT_MAT_DIFFUSE", "shadowCatcher"): "matte", ("NT_MAT_METAL", "ior"): "index"}


def _to_pins(spec, op):
    """The op's values by Octane's pin names. A metal's colour sits on the
    pin `specular`: nothing else may be sent there."""
    op["values"] = {PIN_NAMES.get((spec["nt"], k), k): v for k, v in op["values"].items()}
    if spec["pin"] == "specular":
        for k in ("specular", "specularTex", "specularOsl"):
            op.pop(k, None)
    return op


def _model_op(tag, mat, layer, finder):
    """The op of a Material with an Octane Shading Model: the Material's own
    values and textures as for Operandi's Principled, on the model's Octane
    material, with the model's fields."""
    from . import ops
    spec = MODELS[model_of(layer)]
    kind = spec["kind"]
    if kind != "universal":
        mat = {k: v for k, v in mat.items() if not k.startswith("transmission")}
    op = ops.material_op(tag, mat, finder)
    given = dict(layer.get("values") or {})
    values = {f["pin"]: _value(f, given.get(f["key"], f["default"])) for f in spec["fields"]}
    # always sent: the node keeps what an earlier op set
    ior = op.pop("ior", ops.DEFAULT_IOR)
    if "Refractive Index" not in spec["unused"]:
        values["ior"] = ior
    if kind == "universal":
        values["fake_shadows"] = bool(op.pop("fakeShadows", False) or values["fake_shadows"])
        if not any(k in op for k in ("transmission", "transmissionTex", "transmissionOsl")):
            op["transmission"] = [0.0, 0.0, 0.0]
    if kind not in GLOWS:
        op.pop("emission", None)
    op.update(nt=spec["nt"], colorPin=spec["pin"], values=values)
    return _to_pins(spec, op)


def material_op(tag, mat, layer, finder=None, layers=None):
    """The service's material op for a material tag shaded by one of this
    kit's materials (`layer`: its `kit_layers` entry; `mat`: the tag's
    evaluated values from the snapshot; `layers`: all of kit_layers, for
    the nodes wired into its pins), or None when the layer isn't ours or
    holds no usable node tree."""
    import json as _json
    from . import ops, textures, plugin
    if model_of(layer):
        return _model_op(tag, mat, layer, finder)
    name = kind_of(layer)
    if name is None:
        return None
    spec = KINDS[name]
    values = dict(layer.get("values") or {})
    pin = ops.pin_name(tag)
    if name == "nodes":
        from . import node_graph
        try:
            tree = _json.loads(values.get("tree") or "")
        except ValueError:
            return None
        if isinstance(tree, dict) and tree.get("version") == node_graph.VERSION:
            # format 2 (the Schematic's): checked, then sent as format 1
            if node_graph.problems(tree):
                return None
            tree = node_graph.to_tree(tree)
        if not isinstance(tree, dict) or not tree.get("cm"):
            return None
        return {"op": "material", "tag": pin, "kind": "tree", "tree": tree, "sig": plugin._sig(tree)}
    finder = finder or textures.default()
    out = {}
    for f in spec["fields"]:
        if f["kind"] == "color":
            continue
        out[f["key"]] = _value(f, values.get(f["key"], f["default"]))
    rgb = _rgb(values, next(f["default"] for f in spec["fields"] if f["kind"] == "color"))
    # a colour the texture layers above set wins over the layer's own
    if "albedo" in mat and _differs(mat["albedo"], spec["color"]):
        rgb = [float(c) for c in mat["albedo"]]
    op = {"op": "material", "tag": pin, "kind": "universal", "nt": spec["nt"],
          "colorPin": spec["pin"], "albedo": rgb, "values": out}
    for ours, theirs in ops._TEXTURES:
        found = finder.find(mat.get(ours))
        if found:
            op[theirs] = found
    for ours, theirs in ops._OSL:
        if mat.get(ours):
            op[theirs] = ops.octane_osl(mat[ours], ours == "albedo_osl")
    # a texture stack on a pin wins over the layer's own value for it
    for pin in ("roughness", "metallic", "specular", "opacity"):
        if op.get(pin + "Tex") or op.get(pin + "Osl"):
            out.pop(pin, None)
    _to_pins(spec, op)
    # kit nodes wired into its pins on the material board: sent as a tree
    if layers and layer.get("links"):
        tree = _wired_tree(name, spec, op, layer, layers)
        if tree is not None:
            return {"op": "material", "tag": op["tag"], "kind": "tree", "tree": tree,
                    "sig": plugin._sig(tree)}
    return op


# ------------------------------------------------------------ kit.toml


def _toml_value(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        return repr(round(v, 6))
    if isinstance(v, int):
        return str(v)
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    return '"' + str(v).replace("\\", "\\\\").replace('"', '\\"') + '"'


def manifest_tables():
    """The `[[material]]` and `[[menu]]` tables for kit.toml."""
    lines = ["# Octane materials in the Shader Tree (made by `python3 -m octane_bridge.materials`",
             "# from python/octane_bridge/materials.py; edit there).", ""]
    for name, spec in list(KINDS.items()) + list(MODELS.items()) + list(NODE_KINDS.items()):
        lines += ["[[material]]", "name = %s" % _toml_value(name),
                  "label = %s" % _toml_value(spec["label"])]
        if name in NODE_KINDS:
            lines.append("output = %s" % _toml_value(TEXTURE))
        else:
            lines.append("color = %s" % _toml_value([float(c) for c in spec["color"]]))
        if name in MODELS:
            lines += ["renderer = %s" % _toml_value(RENDERER), "unused = %s" % _toml_value(spec["unused"])]
        lines.append("")
        for f in spec["fields"]:
            lines += ["  [[material.field]]", "  key = %s" % _toml_value(f["key"]),
                      "  label = %s" % _toml_value(f["label"]),
                      "  kind = %s" % _toml_value(f["kind"])]
            if f["kind"] == "choice":
                lines.append("  choices = %s" % _toml_value([c[0] for c in f["choices"]]))
            if f.get("max"):
                lines.append("  max = %d" % f["max"])
            lines.append("  default = %s" % _toml_value(f["default"]))
            if f.get("hint"):
                lines.append("  hint = %s" % _toml_value(f["hint"]))
            if f.get("after"):
                lines.append("  after = %s" % _toml_value(f["after"]))
            if f["port"]:
                lines.append("  port = %s" % _toml_value(f["port"]))
            lines.append("")
    for menu, kinds in (("Add Material", KINDS), ("Add Node", NODE_KINDS)):
        first = True
        for name, spec in kinds.items():
            lines += ["[[menu]]", "path = %s" % _toml_value(
                "/".join(filter(None, ("Octane", menu, spec.get("group"),
                                       spec["label"][len("Octane "):]))))]
            if first:
                lines.append("separator_before = true")
                first = False
            lines += ["command = %s" % _toml_value("operandi.shader.create %s.%s" % (KIT, name)), ""]
    return "\n".join(lines)


def write_manifest(path):
    """Put the tables into kit.toml between the marker lines."""
    begin, end = "# --- Octane materials (begin)", "# --- Octane materials (end)"
    with open(path) as f:
        text = f.read()
    block = begin + "\n" + manifest_tables().rstrip() + "\n" + end
    if begin in text:
        head, _, rest = text.partition(begin)
        _, _, tail = rest.partition(end)
        text = head + block + tail
    else:
        text = text.rstrip() + "\n\n" + block + "\n"
    with open(path, "w") as f:
        f.write(text)


if __name__ == "__main__":
    import os
    write_manifest(os.path.join(os.path.dirname(__file__), "..", "..", "kit.toml"))
