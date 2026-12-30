# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Octane's own settings for Operandi's lights: the Octane Light panel.

Operandi's lights have no place for Octane's light switches (Octane quad or
sphere light instead of the analytic one, toon lights, the emission's
switches, visibility). The panel edits them for the selected light and
keeps them in a tag on it (`octaneLight`, JSON), so they save with the
scene. They reach Octane through the same path as the settings of scenes
made with Octane's plug-in for the reference: plugin.apply_light reads the
plug-in's oc_ channel names, so each field names its channel.

Only values set in the panel are kept: an unset one leaves Operandi's own
(its shadows, its camera visibility).
"""
import json
import math

from . import ops, plugin

TAG = "octaneLight"

# (key, label, kind, default, plug-in channel or None, section)
FIELDS = (
    ("analyticLight", "Analytic Light (off: Octane Quad / Sphere Light)", "check", True, None, "Type"),
    ("toonLight", "Toon Light (point, directional)", "check", False, "oc_toonLight", "Type"),
    ("cameraVisible", "Visible to Camera", "check", False, None, "Visibility"),
    ("shadowVisible", "Visible in Shadows", "check", False, None, "Visibility"),
    ("generalVisibility", "General Visibility", "number", 1.0, "oc_general_visibility", "Visibility"),
    ("visibleOnSpecular", "Visible on Specular", "check", True, "oc_visibleOnSpecular", "Visibility"),
    ("visibleOnScattering", "Visible on Scattering Volumes", "check", True,
     "oc_visibleOnScatteringVolumes", "Visibility"),
    ("transparentEmission", "Transparent Emission", "check", True, "oc_transparentEmission", "Visibility"),
    ("useInPostVolume", "Use in Post Volume", "check", True, "oc_useInPostVolume", "Visibility"),
    ("surfaceBrightness", "Surface Brightness", "check", False, "oc_surfaceBrightness", "Emission"),
    ("castShadows", "Cast Shadows", "check", True, "oc_castShadows", "Emission"),
    ("doubleSided", "Double Sided", "check", False, "oc_doubleSided", "Emission"),
    ("keepInstancePower", "Keep Instance Power", "check", False, "oc_keepInstancePower", "Emission"),
    ("lightPassId", "Light Pass ID", "count", 1, "oc_lightPassId", "Emission"),
    ("samplingRate", "Sampling Rate", "number", 1.0, "oc_samplingRate", "Emission"),
    ("spreadAngle", "Spread Angle", "number", 180.0, "oc_analyticLightSpreadAngle", "Analytic"),
    ("spreadHardness", "Spread Hardness", "number", 1.0, "oc_analyticLightSpreadHardness", "Analytic"),
    ("normalize", "Normalize Power", "check", False, "oc_analyticLightNormalize", "Analytic"),
    ("falloffRadius", "Falloff Radius", "number", 0.0, "oc_analyticLightFalloffRadius", "Analytic"),
    ("throwDistance", "Throw Distance", "number", 1.0, "oc_throwDistance", "Spot"),
    ("barnDoors", "Barn Doors", "check", False, "oc_enableBarnDoors", "Spot"),
    ("barnDoorsSize", "Barn Doors Size", "number", 1.0, "oc_barnDoorsSize", "Spot"),
)
KEYS = tuple(f[0] for f in FIELDS)

# The Operandi light kinds a field means something for (Octane's own light
# for each: analytic quad, disk, sphere and tube lights, the directional
# light, the volume spot); a field not listed is every kind's. The panel
# hides the rest for the selected light (operandi.panel_hide).
_AREA, _POINT = ("area",), ("point", "photometric")
FOR_KINDS = {
    "analyticLight": _AREA + _POINT,
    "toonLight": _POINT + ("directional",),
    "surfaceBrightness": _AREA + _POINT + ("cylinder",),
    "doubleSided": _AREA,
    "useInPostVolume": _AREA + _POINT + ("cylinder", "directional"),
    "spreadAngle": _AREA,
    "spreadHardness": _AREA,
    "normalize": _AREA + _POINT + ("cylinder",),
    "falloffRadius": _AREA + _POINT + ("cylinder",),
    "throwDistance": ("spot",),
    "barnDoors": ("spot",),
    "barnDoorsSize": ("spot",),
}


def hidden(kind):
    """The panel's keys that mean nothing for a light of `kind`."""
    return [k for k in KEYS if k in FOR_KINDS and kind not in FOR_KINDS[k]]

# Operandi's light kinds as the plug-in's record kinds where apply_light
# tells them apart (a toon point light); the rest are passed as Operandi's,
# so no light is dropped (the plug-in drops a sun or spot without "Octane
# Light": that is its own lights' rule, not Operandi's).
_KINDS = {"point": "pointLight", "photometric": "pointLight"}


def defaults(light=None, kept=None):
    """The panel's values where a light has none of its own. `light`: the
    snapshot's, whose own camera visibility decides two of them, unless
    `kept` (the light's panel values) sets it."""
    out = {f[0]: f[3] for f in FIELDS}
    if light:
        seen = bool(light.get("visible_to_camera", False))
        out["cameraVisible"] = seen
        if light.get("kind") in ops.HIDDEN_SPHERES and not (kept or {}).get("cameraVisible", seen):
            out["generalVisibility"] = 0.0
    return out


def parse(values):
    """The fields given (text, as a panel button sends them); unknown keys
    are left out. Raises ValueError(key)."""
    out = {}
    for key, _label, kind, _default, _chan, _section in FIELDS:
        v = values.get(key)
        if v is None or v == "":
            continue
        text = str(v).strip().lower()
        try:
            if kind == "check":
                if text not in ("true", "false", "1", "0", "yes", "no", "on", "off"):
                    raise ValueError
                out[key] = text in ("true", "1", "yes", "on")
            elif kind == "count":
                out[key] = int(float(text))
            else:
                out[key] = float(text)
        except ValueError:
            raise ValueError(key)
    return out


def keep(old, new, light=None):
    """What Apply keeps: the panel sends every field; one left at its
    default and not set before isn't kept, so Operandi's own value stays."""
    base = defaults(light, old)     # what the panel showed
    out = dict(old or {})
    for key, value in new.items():
        if key in out or value != base.get(key):
            out[key] = value
    return out


def encode(values):
    return json.dumps(values, sort_keys=True) if values else ""


def decode(text):
    try:
        doc = json.loads(text or "")
    except ValueError:
        return {}
    if not isinstance(doc, dict):
        return {}
    out = {k: v for k, v in doc.items() if k in KEYS}
    if doc.get("octaneLight") and "analyticLight" not in out:
        out["analyticLight"] = False      # kept by kit 0.5.7: "Octane Quad / Sphere Light"
    return out


def _channels(values):
    ch = {}
    for key, _label, kind, _default, chan, _section in FIELDS:
        if chan and key in values:
            v = values[key]
            ch[chan] = (1 if v else 0) if kind == "check" else v
    if values.get("analyticLight") is False:
        # Octane's quad or sphere light (a mesh emitter) for the analytic one
        ch["oc_octaneLight"] = 1
        ch["oc_analyticLight"] = 0
    return ch


class _NoTextures:
    @staticmethod
    def light_texture(kept):
        return None


# What only Octane's volumetric spotlight has.
_VOLUME_SPOT = ("throwDistance", "barnDoors", "barnDoorsSize")


def apply(entry, kind, values, light=None):
    """Changes one `lights` entry (ops.light_entry) by the light's panel
    values. light: the Operandi light when the entry's power was worked out
    from its Intensity (ops.light_power): some settings change the sum."""
    if not values:
        return entry
    if entry.get("kind") == "SPOT" and any(k in values for k in _VOLUME_SPOT):
        ops.volume_spot(entry)
    kept = {"kind": _KINDS.get(kind, kind or ""), "channels": _channels(values)}
    plugin.apply_light(_NoTextures(), entry, kept)
    if light and entry["kind"] == "VOLSPOT":
        # Octane measures the cone's width at the throw distance
        spot = entry["spot"]
        spot["coneWidth"] = spot["throwDistance"] * math.tan(math.radians(entry["cone"] / 2.0))
    if light and entry["kind"] in ("TOONPOINT", "TOONDIR"):
        entry["emission"]["power"] = float(light.get("intensity", 1.0))    # no physical unit
    elif light and values.get("surfaceBrightness") and entry["kind"] != "VOLSPOT":
        ops.surface_brightness(entry, light)
    layer = dict(entry.get("layer") or {})
    if "cameraVisible" in values:
        layer["camera_visibility"] = bool(values["cameraVisible"])
        if values["cameraVisible"] and "generalVisibility" not in values:
            layer["general_visibility"] = 1.0
    if "shadowVisible" in values:
        layer["shadow_visibility"] = bool(values["shadowVisible"])
    if layer:
        entry["layer"] = layer
    return entry


def describe(values):
    if not values:
        return "Operandi's values"
    labels = dict((f[0], f[1]) for f in FIELDS)
    parts = []
    for key in KEYS:
        if key in values:
            v = values[key]
            parts.append("%s %s" % (labels[key], ("on" if v else "off") if isinstance(v, bool) else v))
    return ", ".join(parts)
