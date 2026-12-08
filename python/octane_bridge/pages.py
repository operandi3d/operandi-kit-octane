# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Leonard Billeke
"""Octane's own settings that Operandi's scene has no place for: the
kernel's depths and sampling, the camera imager (exposure, tone mapping,
denoiser), post processing and how the environment is used. Each page is
a kit panel (kit.toml: kernel, imager, passes, environment) that the render view's
buttons open; Apply sends the page and keeps it with the scene.

A field is (key, label, kind, default, node, pins, section). `pins` names
the Octane pin; "a|b" lists the names a pin has on different kernels, and
the service sets the first one the node has (op "nodepins", PROTOCOL.md).
Values are kept on the render camera's tag, else in settings.json in the
bridge folder, like the compositor's comps.
"""
import json
import os

TAG = "octane_settings"

# The defaults are Octane's own (path tracing kernel; read from Octane
# 2027.1). A node none of whose values differ from them is not sent until
# one does, so a kernel keeps its own defaults (direct lighting's depths).
# node -> (Octane node type, render target pin); the Kernel and the
# Environment are the bridge's own nodes, made by "settings" and
# "environment", so only their pins are set
NODES = {
    "Kernel": (None, None),
    "Environment": (None, None),
    "Imager": ("NT_IMAGER_CAMERA", "imager"),
    "Postproc": ("NT_POSTPROCESSING", "postproc"),
    "RenderLayer": ("NT_RENDER_LAYER", "renderLayer"),
    # made by the passes ("aovs"): only its pins
    "Render AOVs": (None, None),
}

# A "choice" field's entries, in Octane's order (the value is the index).
CHOICES = {
    "layerMode": ("Normal", "Hide Inactive Layers", "Only Side Effects", "Hide From Camera"),
}

FIELDS = {
    "kernel": (
        ("diffuseDepth", "Diffuse Depth", "count", 8, "Kernel", "maxDiffuseDepth|diffusedepth", "Kernel"),
        ("glossyDepth", "Specular Depth", "count", 24, "Kernel", "maxGlossyDepth|glossydepth", "Kernel"),
        ("scatterDepth", "Scatter Depth", "count", 8, "Kernel", "maxScatterDepth", "Kernel"),
        ("giClamp", "GI Clamp", "number", 1000000.0, "Kernel", "giClamp", "Kernel"),
        ("rayEpsilon", "Ray Epsilon", "number", 0.0001, "Kernel", "rayepsilon", "Kernel"),
        ("filterSize", "Filter Size", "number", 1.2, "Kernel", "filtersize", "Kernel"),
        ("aoDistance", "AO Distance (Direct Lighting)", "number", 3.0, "Kernel", "aodist", "Kernel"),
        ("alphaShadows", "Alpha Shadows", "check", True, "Kernel", "alphashadows", "Kernel"),
        ("alphaChannel", "Alpha Channel", "check", False, "Kernel", "alphachannel", "Alpha"),
        ("keepEnvironment", "Keep Environment", "check", False, "Kernel", "keep_environment", "Alpha"),
        ("adaptive", "Adaptive Sampling", "check", False, "Kernel", "adaptiveSampling", "Adaptive Sampling"),
        ("noiseThreshold", "Noise Threshold", "number", 0.02, "Kernel", "noiseThreshold", "Adaptive Sampling"),
        ("minAdaptive", "Min Adaptive Samples", "count", 512, "Kernel", "minAdaptiveSamples", "Adaptive Sampling"),
    ),
    "imager": (
        ("exposure", "Exposure", "number", 1.0, "Imager", "exposure", "Imager"),
        ("hotpixel", "Hotpixel Removal", "number", 1.0, "Imager", "hotpixel_removal", "Imager"),
        ("vignetting", "Vignetting", "number", 0.0, "Imager", "vignetting", "Imager"),
        ("saturation", "Saturation", "number", 1.0, "Imager", "saturation", "Imager"),
        ("partialAlpha", "Disable Partial Alpha", "check", False, "Imager", "disablePartialAlpha", "Imager"),
        ("dithering", "Dithering", "check", False, "Imager", "dithering", "Imager"),
        ("minDisplay", "Min Display Samples", "count", 1, "Imager", "min_display_samples", "Imager"),
        ("aces", "ACES Tone Mapping", "check", False, "Imager", "acesToneMapping", "Tone Mapping"),
        ("highlights", "Highlight Compression", "number", 0.0, "Imager", "highlightCompression", "Tone Mapping"),
        ("clipToWhite", "Clip to White", "number", 0.0, "Imager", "saturate_to_white", "Tone Mapping"),
        ("neutral", "Neutral Response", "check", False, "Imager", "neutralResponse", "Tone Mapping"),
        ("gamma", "Gamma", "number", 1.0, "Imager", "gamma", "Tone Mapping"),
        ("denoise", "Denoiser", "check", False, "Imager", "denoiser", "Denoiser"),
        ("post", "Post Processing", "check", False, "Postproc", "on_off", "Post Processing"),
        ("cutoff", "Cutoff", "number", 0.0, "Postproc", "cutoff", "Post Processing"),
        ("bloom", "Bloom Power", "number", 1.0, "Postproc", "bloom_power", "Post Processing"),
        ("glare", "Glare Power", "number", 1.0, "Postproc", "glare_power", "Post Processing"),
    ),
    "passes": (
        ("layerOn", "Render Layer", "check", False, "RenderLayer", "enabled", "Render Layer"),
        ("layerId", "Active Layer ID", "count", 1, "RenderLayer", "layerId", "Render Layer"),
        ("layerInvert", "Invert", "check", False, "RenderLayer", "invert", "Render Layer"),
        ("layerMode", "Mode", "choice", 0, "RenderLayer", "mode", "Render Layer"),
        ("cryptoBins", "Cryptomatte Bins", "count", 6, "Render AOVs", "renderPassCryptomatteCount",
         "Cryptomatte"),
    ),
    "environment": (
        ("importance", "Importance Sampling", "check", True, "Environment", "importance_sampling", "Environment"),
        ("castPhotons", "Cast Photons", "check", True, "Environment", "castPhotons", "Environment"),
    ),
}

PAGES = tuple(FIELDS)


def keys(page):
    return [f[0] for f in FIELDS[page]]


def defaults():
    return {page: {f[0]: f[3] for f in fields} for page, fields in FIELDS.items()}


def parse(page, values):
    """The page's values from command arguments (text, as a panel button
    sends them); unknown keys are left out. Raises ValueError(key)."""
    out = {}
    for key, _label, kind, _default, _node, _pin, _section in FIELDS[page]:
        if key not in values or values[key] is None:
            continue
        text = str(values[key]).strip()
        try:
            if kind == "check":
                low = text.lower()
                if low not in ("true", "false", "1", "0", "yes", "no", "on", "off"):
                    raise ValueError
                out[key] = low in ("true", "1", "yes", "on")
            elif kind == "choice":
                names = CHOICES[key]
                low = [n.lower() for n in names]
                if text.lower() in low:
                    out[key] = low.index(text.lower())
                    continue
                n = int(float(text))
                if not 0 <= n < len(names):
                    raise ValueError
                out[key] = n
            elif kind == "count":
                n = int(float(text))
                if n < 0:
                    raise ValueError
                out[key] = n
            else:
                out[key] = float(text)
        except ValueError:
            raise ValueError(key)
    return out


def node_ops(values):
    """One "nodepins" op per Octane node with the values of every page
    (defaults where a page wasn't applied): {node: op}."""
    merged = defaults()
    for page, vals in (values or {}).items():
        if page in merged:
            merged[page].update(vals)
    ops = {}
    for page, fields in FIELDS.items():
        for key, _label, _kind, _default, node, pins, _section in fields:
            op = ops.get(node)
            if op is None:
                nt, rt_pin = NODES[node]
                op = {"op": "nodepins", "node": node, "pins": {}}
                if nt:
                    op["nt"] = nt
                    op["rtPin"] = rt_pin
                ops[node] = op
            op["pins"][pins] = merged[page][key]
    return ops


def describe(page, values):
    """Lines for the page's status: what differs from Octane's defaults."""
    vals = dict(defaults()[page])
    vals.update((values or {}).get(page, {}))
    changed = ["%s %s" % (f[1], _fmt(vals[f[0]], f[0])) for f in FIELDS[page] if vals[f[0]] != f[3]]
    return ", ".join(changed) if changed else "Octane's defaults"


def _fmt(v, key=None):
    if key in CHOICES and isinstance(v, int) and 0 <= v < len(CHOICES[key]):
        return CHOICES[key][v]
    if isinstance(v, bool):
        return "on" if v else "off"
    if isinstance(v, float):
        return ("%.4f" % v).rstrip("0").rstrip(".")
    return str(v)


def encode(values):
    return json.dumps(values, sort_keys=True)


def decode(text):
    try:
        doc = json.loads(text or "")
    except ValueError:
        return {}
    if not isinstance(doc, dict):
        return {}
    out = {}
    for page in PAGES:
        vals = doc.get(page)
        if isinstance(vals, dict):
            known = {k: v for k, v in vals.items() if k in keys(page)}
            if known:
                out[page] = known
    return out


class Store:
    """Where the settings are kept: the render camera's tag, else a file."""

    def __init__(self, folder, tag_get=None, tag_set=None):
        self.path = os.path.join(folder, "settings.json")
        self.tag_get = tag_get
        self.tag_set = tag_set

    def load(self, camera):
        if camera is not None and self.tag_get is not None:
            try:
                vals = decode(self.tag_get(camera, TAG))
            except Exception:
                vals = {}
            if vals:
                return vals
        try:
            with open(self.path) as f:
                return decode(f.read())
        except OSError:
            return {}

    def save(self, camera, values):
        if camera is not None and self.tag_set is not None:
            try:
                self.tag_set(camera, TAG, encode(values) if values else "")
            except Exception:
                pass
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        with open(self.path, "w") as f:
            f.write(json.dumps(values, indent=1, sort_keys=True))


def changed_nodes(values):
    """The nodes with a value that isn't Octane's default."""
    out = set()
    for page, vals in (values or {}).items():
        for f in FIELDS.get(page, ()):
            if f[0] in vals and vals[f[0]] != f[3]:
                out.add(f[4])
    return out
