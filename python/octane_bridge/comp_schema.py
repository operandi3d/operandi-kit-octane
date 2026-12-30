# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""What each compositor layer can be set to: the Octane pins of the
output AOV layer nodes with their labels, defaults and ranges, and the
render AOVs a pass layer can read. Taken from qkLiveBridge's comp schema
(Octane 2027.1); the settings menu of a layer in the Compositor view and
"+ Layer" are built from it.

A pin is (name, label, type, default, min, max, choices, group): type
bool, float, int or enum; min and max are the slider's range (None:
open); choices [(label, value)] for an enum; group a submenu or None.
Colour, texture, OCIO and link pins aren't here (they aren't values a
menu sets).
"""

F, I, B, E = "float", "int", "bool", "enum"


def _pin(name, label, kind, default, lo=None, hi=None, choices=None, group=None):
    return (name, label, kind, default, lo, hi, choices, group)


_CHANNELS = [("RGB", 1), ("Alpha", 2), ("RGB + alpha", 0)]
_SPREAD = [
    _pin("spreadStart", "Spread start", F, 1e-4, 5e-5, 1e-3, group="Spread"),
    _pin("spreadEnd", "Spread end", F, 1.0, 1e-3, 1.0, group="Spread"),
    _pin("spectral_intensity", "Colorize strength", F, 0.0, 0.0, 1.0, group="Colorize"),
    _pin("spectral_shift", "Colorize phase", F, 0.5, 0.0, 1.0, group="Colorize"),
]
_CRYPTO_TYPES = [("Material node name", 2001), ("Material pin name", 2002),
                 ("Object node name", 2003), ("Object pin name", 2007),
                 ("Geometry node name", 2008), ("Render layer", 2009),
                 ("User instance ID", 2010)]


def _light_mixer():
    pins = [
        _pin("sunlightEnabled", "Sunlight enabled", B, False, group="Sunlight"),
        _pin("sunlightScale", "Sunlight multiplier", F, 1.0, 0.0, 100.0, group="Sunlight"),
        _pin("envLightEnabled", "Ambient light enabled", B, False, group="Ambient light"),
        _pin("envLightScale", "Ambient light multiplier", F, 1.0, 0.0, 100.0, group="Ambient light"),
    ]
    for k in range(1, LIGHT_IDS + 1):
        group = "Light ID %d" % k
        pins.append(_pin("light%dEnabled" % k, "Light ID %d enabled" % k, B, False, group=group))
        # Octane spells this one with a capital L
        pins.append(_pin("Light%dScale" % k, "Light ID %d multiplier" % k, F, 1.0, 0.0, 100.0, group=group))
    return pins


LIGHT_IDS = 20

_CURVE_MODES = [("Keep hue, by maximum channel", 2), ("Keep hue, by maximum channel (smooth)", 3),
                ("Keep hue, by luminance", 1), ("Shift saturation, by max and min", 4),
                ("Shift saturation, by max and min (smooth)", 5), ("Each RGB channel", 0)]


def _curve():
    """Octane's own pins and the points of its curves (comp_looks.CURVE):
    those are attributes of the node, not pins."""
    from . import comp_looks
    return [_pin(name, label if group is None else "%s %s" % (group, label), F, x, 0.0, 1.0, group=group)
            for name, label, x, group in comp_looks.curve_fields()] + [
        _pin("customCurveMode", "Curve Mode", E, 2, choices=_CURVE_MODES),
        _pin("customCurveMaxValue", "Maximum HDR value", F, 1.0, 1.0, 100.0)]


PINS = {
    "ADD_BLOOM": [_pin("bloom_power", "Strength", F, 0.1, 0.0, 1.0)] + _SPREAD,
    "ADD_CHROMATIC_ABERRATION": [_pin("chromaticAberrationIntensity", "Strength", F, 0.5, 0.0, 1.0)],
    "ADD_GLARE": [
        _pin("glare_power", "Strength", F, 0.1, 0.0, 1.0),
        _pin("glare_ray_amount", "Ray count", I, 1, 1, 8),
        _pin("glare_angle", "Angle", F, 0.0, -90.0, 90.0),
        _pin("glare_blur", "Angle blur", F, 0.1, 0.1, 10.0),
    ] + _SPREAD,
    "ADD_LENS_FLARE": [_pin("lensFlare", "Strength", F, 0.01, 0.0, 1.0),
                       _pin("lensFlareExtent", "Extent", F, 2.0, 0.0, 10.0)],
    "ADD_VIGNETTE": [_pin("vignetting", "Strength", F, 0.5, 0.0, 1.0)],
    "ADJUST_BRIGHTNESS": [_pin("luminance", "Luminance", F, 1.0, 0.0, 100.0)],
    "ADJUST_CONTRAST": [_pin("contrast", "Contrast", F, 0.0, 0.0, 1000.0)],
    "ADJUST_HUE": [_pin("hue", "Hue shift", F, 0.0, -180.0, 180.0)],
    "ADJUST_OPACITY": [_pin("opacity", "Opacity", F, 1.0, 0.0, 1.0),
                       _pin("affectOcclusionOnly", "Affect occlusion only", B, False)],
    "ADJUST_SATURATION": [_pin("saturation", "Saturation", F, 1.0, 0.0, 2.0)],
    "ADJUST_WHITE_BALANCE": [],
    "APPLY_CAMERA_RESPONSE_CURVE": [_pin("neutralResponse", "Neutral", B, False)],
    "APPLY_CUSTOM_CURVE": _curve(),
    "APPLY_LUT": [_pin("strength", "Strength", F, 1.0, 0.0, 1.0)]
    + [_pin(name, label, E, 1, choices=[("sRGB", 1), ("Linear sRGB", 2)])
       for name, label in (("inputColorSpace", "Input color space"), ("outputColorSpace", "Output color space"))],
    "APPLY_OCIO_LOOK": [],      # the look's name is the kit's (comp_menu.look_fields)
    "APPLY_GAMMA_CURVE": [_pin("gamma", "Gamma", F, 1.0, 0.01, 100.0)],
    "APPLY_IMAGER_AND_POST_PROCESSING": [_pin("applyTonemapping", "Convert for SDR display", B, True)],
    "BLEND_CRYPTOMATTE_MASK": [_pin("cryptomatteType", "Type", E, 2001, choices=_CRYPTO_TYPES)],
    "BLEND_LAYERS": [],      # a pre-comp: a layer group
    "BLEND_TEXTURE": [],     # an image layer (comp_image): its placement is the kit's
    "BLEND_IMAGE": [_pin("premultiplied_alpha", "Premultiplied alpha", B, True)],
    "BLEND_LIGHT_MIXER": _light_mixer(),
    "BLEND_RENDER_AOV": [],
    "BLEND_SOLID_COLOR": [_pin("alphachannel", "Alpha", F, 1.0, 0.0, 1.0)],
    "BLUR": [_pin("radius", "Radius", F, 0.005, 0.0, 1.0)],
    "BOOST_HIGHLIGHTS": [_pin("multiplier", "Multiplier", F, 10.0, 1.0, 1000.0),
                         _pin("threshold", "Threshold", F, 1.0, 0.0, 10.0),
                         _pin("thresholdSoftness", "Threshold softness", F, 1.0, 0.0, 10.0)],
    "CLAMP": [_pin("min", "Minimum", F, 0.0), _pin("max", "Maximum", F, 1.0),
              _pin("colorChannelGroup", "Channels", E, 1, choices=_CHANNELS)],
    "CONVERT_FOR_SDR_DISPLAY_ACES": [],
    "CONVERT_FOR_SDR_DISPLAY_AGX": [_pin("punchy", "Punchy", B, False)],
    "CONVERT_FOR_SDR_DISPLAY_BASIC": [_pin("highlightCompression", "Highlight compression", F, 0.0, 0.0, 1.0),
                                      _pin("saturate_to_white", "Clip to white", F, 0.0, 0.0, 1.0)],
    "CONVERT_FOR_SDR_DISPLAY_SMOOTH": [_pin("highlightRolloff", "Highlight rolloff", F, 0.5, 0.0, 2.0),
                                       _pin("desaturateHighlights", "Desaturate highlights", B, True),
                                       _pin("saturationRolloff", "Saturation rolloff", F, 0.5, 0.0, 2.0)],
    "DITHER": [],
    "EXPAND_CONTRACT": [_pin("distance", "Distance", F, 0.005, -0.02, 0.02),
                        _pin("rgbMode", "RGB mode", E, 0, choices=[("Color (follow alpha)", 0),
                                                                    ("Masks (per-channel)", 1)])],
    "INVERT": [_pin("invertColorSpace", "Color space", E, 1, choices=[("sRGB", 1), ("Linear sRGB", 2)]),
               _pin("colorChannelGroup", "Channels", E, 1, choices=_CHANNELS)],
    "MAP_RANGE": [_pin("inputMin", "Input minimum", F, 0.0), _pin("inputMax", "Input maximum", F, 1.0),
                  _pin("outputMin", "Output minimum", F, 0.0), _pin("outputMax", "Output maximum", F, 1.0),
                  _pin("clamp", "Clamp", B, True),
                  _pin("colorChannelGroup", "Channels", E, 1, choices=_CHANNELS)],
    "OPEN_IMAGE_DENOISE": [_pin("prefilter", "Prefilter auxiliary inputs", B, False),
                           _pin("denoiserQuality", "Quality", E, 2, choices=[("Fast", 0), ("Balanced", 1),
                                                                              ("High", 2)])],
    "REMOVE_HOT_PIXELS": [_pin("hotpixel_removal", "Strength", F, 0.7, 0.0, 1.0)],
    "SHARPEN": [_pin("sharpness", "Strength", F, 1.0, 0.0, 2.0),
                _pin("radius", "Radius", F, 0.005, 0.0, 0.01)],
}


def pins(nt_suffix):
    return PINS.get(nt_suffix, [])


def pin(nt_suffix, name):
    for p in pins(nt_suffix):
        if p[0] == name:
            return p
    return None


def _aovs():
    out = [("", "Beauty", 0), ("", "Denoised beauty", 43)]
    surfaces = [("Diffuse", 3), ("Diffuse direct", 4), ("Diffuse indirect", 5),
                ("Diffuse filter (beauty)", 6), ("Reflection", 7), ("Reflection direct", 8),
                ("Reflection indirect", 9), ("Reflection filter (beauty)", 10), ("Refraction", 11),
                ("Refraction filter (beauty)", 12), ("Transmission", 13),
                ("Transmission filter (beauty)", 14), ("Subsurface scattering", 15), ("Emission", 1),
                ("Environment", 2), ("Denoise albedo", 123), ("Denoise normal", 40)]
    out += [("Beauty - surfaces", l, i) for l, i in surfaces]
    out += [("Beauty - volumes", l, i) for l, i in (("Volume", 35), ("Volume emission", 37),
                                                    ("Volume mask", 36))]
    light = [("Sunlight", 22), ("Sunlight direct", 56), ("Sunlight indirect", 57),
             ("Ambient light", 21), ("Ambient light direct", 54), ("Ambient light indirect", 55)]
    for k in range(1, LIGHT_IDS + 1):
        base, direct, indirect = (22 + k, 57 + k, 65 + k) if k <= 8 else (76 + k, 88 + k, 100 + k)
        light += [("Light ID %d" % k, base), ("Light ID %d direct" % k, direct),
                  ("Light ID %d indirect" % k, indirect)]
    out += [("Light", l, i) for l, i in light]
    out += [("Render layer", l, i) for l, i in (("Layer shadows", 17), ("Black layer shadows", 18),
                                                ("Layer reflections", 20))]
    aux = [("Alpha", 126), ("Shadow", 32), ("Irradiance", 33), ("Light direction", 34), ("Noise", 31),
           ("Post processing", 16)]
    out += [("Auxiliary", l, i) for l, i in aux]
    info = [("Ambient occlusion", 1010), ("Z-depth", 1003), ("Normal (geometric)", 1000),
            ("Normal (shading)", 1001), ("Normal (smooth)", 1008), ("Normal (tangent)", 1015),
            ("Position", 1002), ("UV coordinates", 1005), ("Motion vector", 1011), ("Material ID", 1004),
            ("Object ID", 1009), ("Light pass ID", 1014), ("Render layer ID", 1012),
            ("Render layer mask", 1013), ("Wireframe", 1007), ("Opacity", 1016), ("Roughness", 1018),
            ("Index of refraction", 1019), ("Metalness", 1028), ("Baking group ID", 1017),
            ("Object layer color", 1024)]
    out += [("Info", l, i) for l, i in info]
    return out


# (group, label, Octane's AOV id): what a pass layer can read.
AOVS = _aovs()
AOV_GROUPS = tuple(dict.fromkeys(a[0] for a in AOVS))

# The render passes settings (pages.py "passes") that turn an AOV on,
# where its name there isn't the AOV's own.
_SWITCH_NAMES = {
    "ambient light": "Environment Light",
    "normal (geometric)": "Geometric Normal", "normal (shading)": "Shading Normal",
    "normal (smooth)": "Smooth Normal", "normal (tangent)": "Tangent Normal",
    "index of refraction": "IOR", "black layer shadows": "Layer Black Shadows",
    "diffuse filter (beauty)": "Diffuse Filter", "reflection filter (beauty)": "Reflection Filter",
    "refraction filter (beauty)": "Refraction Filter",
    "transmission filter (beauty)": "Transmission Filter",
}
_SWITCH_NAMES.update({"light id %d" % k: "Light Pass %d" % k for k in range(1, 9)})


def _plain(text):
    return "".join(ch for ch in str(text).lower() if ch.isalnum())


def aov(name):
    """(group, label, id) of an AOV by its label (any case; Octane's own
    pass names, such as "Light ID 2", read the same), or None."""
    want = _plain(name)
    for a in AOVS:
        if _plain(a[1]) == want:
            return a
    alias = {_plain(v): k for k, v in _SWITCH_NAMES.items()}.get(want)
    if alias:
        return aov(alias)
    return None


def pass_switch(name, fields):
    """The key of the render passes setting that turns AOV `name` on
    (fields: pages.FIELDS["passes"]), or None (Beauty is always on)."""
    a = aov(name)
    if a is None or a[2] in (0, 43):
        return None
    want = _plain(_SWITCH_NAMES.get(a[1].lower(), a[1]))
    for f in fields:
        if _plain(f[1]) == want:
            return f[0]
    return None
