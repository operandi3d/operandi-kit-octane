# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Protocol ops (PROTOCOL.md) from a host-neutral scene snapshot.

The snapshot is plain data (see SNAPSHOT in PROTOCOL.md); in Operandi the
kit API 2 scene reader fills it. The maths is qkLiveBridge's scene.py
without the Modo channel reads.
"""
import math
import re

from . import mesh_lights, textures
from .objfile import pin_name


def octane_matrix(rows):
    """Rows 0-2 the axes, row 3 the position (row-vector convention) ->
    Octane's 3x4 in column-vector convention, translation in column 4."""
    return [[rows[0][c], rows[1][c], rows[2][c], rows[3][c]] for c in range(3)]


def horizontal_fov(focal, ap_x, ap_y, fit, res_x, res_y):
    """Octane's thin lens camera takes the horizontal field of view in
    degrees; the film fit decides which side of the film gate is kept."""
    aspect = float(res_x) / float(res_y) if res_y else 1.0
    gate = ap_x / ap_y if ap_y else aspect
    if fit == "horizontal" or (fit == "fill" and aspect >= gate) or (fit == "overscan" and aspect < gate):
        return math.degrees(2.0 * math.atan(ap_x / (2.0 * focal)))
    vfov = 2.0 * math.atan(ap_y / (2.0 * focal))
    return math.degrees(2.0 * math.atan(math.tan(vfov / 2.0) * aspect))


def resolution(render, scale):
    """Preview resolution from the full render size. A negative scale fits the
    longer side into that many pixels (-1280 = at most 1280 px)."""
    w, h = int(render.get("width", 1920)), int(render.get("height", 1080))
    if scale < 0:
        scale = min(1.0, -scale / float(max(w, h, 1)))
    return [max(16, int(w * scale)), max(16, int(h * scale))]


# Octane's kernels by the names the settings op takes (service 0.8.15).
KERNELS = ("pathtracing", "directlighting", "photontracing", "pmc", "info")


# The live picture's longest side: the render view shows Octane's frame as
# a texture, and a frame past the GPU's limit (8192 on most) can't be
# shown. Renders to files (render_job.py) keep their full size.
PREVIEW_MAX_SIDE = 4096


def preview_resolution(render, scale):
    w, h = resolution(render, scale)
    longest = max(w, h)
    if longest <= PREVIEW_MAX_SIDE:
        return [w, h]
    f = PREVIEW_MAX_SIDE / float(longest)
    return [max(16, int(w * f)), max(16, int(h * f))]


def settings_op(render, scale=0.5, max_samples=None, kernel=None, shared_view=False,
                full_size=False):
    op = {"op": "settings", "res": (resolution if full_size else preview_resolution)(render, scale)}
    if max_samples:
        op["maxSamples"] = int(max_samples)
    if kernel:
        op["kernel"] = kernel
    if shared_view:
        op["sharedView"] = True     # the view shows out/frame.shm: no BMP a frame
    return op


def camera_op(cam, render):
    """cam: world (4 rows, row 2 the camera's back), and either Operandi's
    snapshot values (fov in horizontal degrees, lens_shift as a fraction of
    the picture, aperture_radius in metres, ortho_width) or physical ones
    (focal_length, aperture [x, y] film gate in metres, film_fit, offset).
    Both: projection, focus_distance, dof."""
    rows = cam["world"]
    pos = list(rows[3][:3])
    fwd = [-rows[2][0], -rows[2][1], -rows[2][2]]
    focus = float(cam.get("focus_distance", 4.0))
    ortho = cam.get("projection") == "orthographic"
    if "fov" in cam:
        fov = float(cam["fov"])
        shift = [float(v) for v in cam.get("lens_shift", (0.0, 0.0))]
        radius = float(cam.get("aperture_radius", 0.0))
    else:
        focal = float(cam.get("focal_length", 0.05))
        ap_x, ap_y = (float(a) for a in cam.get("aperture", (0.036, 0.024)))
        off = cam.get("offset", (0.0, 0.0))
        fov = horizontal_fov(focal, ap_x, ap_y, cam.get("film_fit", "fill"),
                             render.get("width", 1920), render.get("height", 1080))
        shift = [float(off[0]) / ap_x if ap_x else 0.0, float(off[1]) / ap_y if ap_y else 0.0]
        radius = focal / max(0.1, float(cam.get("f_stop", 4.0))) / 2.0
    op = {
        "op": "camera",
        "pos": pos,
        "target": [pos[i] + fwd[i] * focus for i in range(3)],
        "up": list(rows[1][:3]),
        "fov": fov,
        "orthographic": ortho,
        "lensShift": shift,
    }
    if ortho and cam.get("ortho_width"):
        op["scale"] = float(cam["ortho_width"])
    if cam.get("dof"):
        op["aperture"] = radius * 100.0        # Octane: radius in centimetres
        op["focalDepth"] = focus
        op["autofocus"] = False
    else:
        op["aperture"] = 0.0
    return op


_TEXTURES = (("albedo_tex", "albedoTex"), ("roughness_tex", "roughnessTex"),
             ("metallic_tex", "metallicTex"), ("specular_tex", "specularTex"),
             ("opacity_tex", "opacityTex"),
             ("bump_tex", "bumpTex"), ("normal_tex", "normalTex"))

# Texture layer stacks (masks, blend modes, layer opacity) that Operandi
# writes as OSL texture shaders, by input.
_OSL = (("albedo_osl", "albedoOsl"), ("roughness_osl", "roughnessOsl"),
        ("metallic_osl", "metallicOsl"), ("specular_osl", "specularOsl"),
        ("opacity_osl", "opacityOsl"), ("bump_osl", "bumpOsl"))


_IMAGE_LOOKUP = re.compile(
    r'(?P<head>color (?P<to>\w+) = texture\((?P<img>img\d+), \w+\[0\], )1\.0 - (?P<rest>[^;]*;)')
_IMAGE_FILE = re.compile(r'string (img\d+) = "((?:[^"\\]|\\.)*)"')
_EIGHT_BIT = (".png", ".jpg", ".jpeg", ".bmp", ".gif", ".tga", ".tif", ".tiff")
_SRGB = """float op_srgb(float c) { return c <= 0.04045 ? c / 12.92 : pow((c + 0.055) / 1.055, 2.4); }

"""


def octane_osl(code, colour):
    """Operandi's texture shader for Octane. Octane's texture() counts t up
    the picture where OSL counts it down, and gives an image's numbers as
    they are in the file: `colour` turns those of 8-bit files from sRGB to
    light, like the service's image nodes (measured in Octane 2027.1)."""
    files = {name: path.lower() for name, path in _IMAGE_FILE.findall(code)}
    decoded = []

    def lookup(m):
        line = m.group("head") + m.group("rest")
        if colour and files.get(m.group("img"), "").endswith(_EIGHT_BIT):
            to = m.group("to")
            decoded.append(to)
            line += "\n  %s = color(op_srgb(%s[0]), op_srgb(%s[1]), op_srgb(%s[2]));" % (to, to, to, to)
        return line

    code = _IMAGE_LOOKUP.sub(lookup, code)
    if decoded:
        code = code.replace("shader OperandiTexture(", _SRGB + "shader OperandiTexture(", 1)
    return code


def object_layer(render):
    """The Octane object layer for a mesh's render flags (scene snapshot
    `render`: camera, shadows), or None when they are Octane's defaults."""
    if not render:
        return None
    layer = {}
    if render.get("camera") is False:
        layer["camera_visibility"] = False
    if render.get("shadows") is False:
        layer["shadow_visibility"] = False
    return layer or None


def material_op(tag, mat, finder=None):
    """mat: albedo [r, g, b], roughness, metallic, specular, opacity and
    optional image paths albedo_tex, roughness_tex, bump_tex, normal_tex.
    Images are looked for with `finder` (textures.Finder); missing or empty
    ones are left out (Octane would stop at a missing file and crash on an
    empty one). albedo_osl, roughness_osl: OSL shader code, used before
    the image."""
    finder = finder or textures.default()
    op = {"op": "material", "tag": pin_name(tag), "kind": "universal"}
    for key in ("roughness", "metallic", "specular", "opacity"):
        if key in mat:
            op[key] = float(mat[key])
    if "albedo" in mat:
        op["albedo"] = [float(c) for c in mat["albedo"]]
    for ours, theirs in _TEXTURES:
        found = finder.find(mat.get(ours))
        if found:
            op[theirs] = found
    # Procedurals, blends, images through a Texture Locator: an OSL texture
    # shader written by Operandi (the service compiles it in an OSL node).
    for ours, theirs in _OSL:
        if mat.get(ours):
            op[theirs] = octane_osl(mat[ours], ours == "albedo_osl")
    _see_through(op, mat, finder)
    _emission(op, mat, finder)
    return op


def _emission(op, mat, finder):
    """The light a surface gives off (Luminous Intensity, W/sr/m2, times its
    colour). With Surface Brightness on, Octane's power is that radiance
    itself. In Operandi's mix with glass only the surface's share glows."""
    strength = float(mat.get("emission_strength", 0.0))
    strength *= 1.0 - max(0.0, min(1.0, float(mat.get("transmission", 0.0))))
    if strength <= 0.0:
        return
    e = {"power": strength}
    image = finder.find(mat.get("emission_tex"))
    if mat.get("emission_osl"):
        e["osl"] = octane_osl(mat["emission_osl"], True)
    elif image:
        e["tex"] = image
    else:
        e["color"] = [float(c) for c in mat.get("emission_color") or (1.0, 1.0, 1.0)]
    op["emission"] = e


# The index Octane's Universal material starts with.
DEFAULT_IOR = 1.5


def _mix(a, b, amount):
    return a + (b - a) * amount


def _see_through(op, mat, finder):
    """Glass onto a Universal material: Operandi mixes the surface with a
    glass by Transparent Amount (snapshot `transmission`). Octane has one
    roughness, specular and index for both, so those move towards the glass
    by the amount and the surface's own colour makes room for it. The
    roughness is the glass's: it blurs what is seen through it."""
    ior = float(mat.get("ior", DEFAULT_IOR))
    image = finder.find(mat.get("transmission_tex"))
    osl = mat.get("transmission_osl")
    amount = max(0.0, min(1.0, float(mat.get("transmission", 0.0))))
    if amount or image or osl:
        colour = [float(c) for c in mat.get("transmission_color") or (1.0, 1.0, 1.0)]
        op["transmission"] = [c * amount for c in colour]
        ior = float(mat.get("transmission_ior", ior))
        # without it direct light stops at the glass: a lamp behind its own
        # cover would light nothing
        op["fakeShadows"] = True
        if osl:
            op["transmissionOsl"] = octane_osl(osl, False)
        elif image:
            op["transmissionTex"] = image
        elif amount:
            if "albedo" in op:
                op["albedo"] = [c * (1.0 - amount) for c in op["albedo"]]
            if "roughness" in op and "transmission_roughness" in mat:
                op["roughness"] = float(mat["transmission_roughness"])
            if "specular" in op:
                op["specular"] = _mix(op["specular"], 1.0, amount)
            if amount == 1.0:       # nothing of the surface itself is left
                for key in ("albedoTex", "albedoOsl"):
                    op.pop(key, None)
                op["albedo"] = [0.0, 0.0, 0.0]
    if abs(ior - DEFAULT_IOR) > 1e-6:
        op["ior"] = ior


def _mean(colours):
    cs = [c for c in colours if c]
    if not cs:
        return [1.0, 1.0, 1.0]
    return [sum(float(c[i]) for c in cs) / len(cs) for i in range(3)]


def gradient_osl(env, dome=(0.0, 0.0, 0.0)):
    """An OSL texture for Octane's texture environment with Operandi's
    gradient (environment.rs color_at_height): the height s is the sine of
    the elevation, from the environment's spherical v (0 at the nadir, 1 at
    the zenith). dome: what dome lights add, in the gradient's own measure.
    Provisional until checked in Octane."""
    def c(key, default):
        v = [float(x) for x in (env.get(key) or default)]
        return "color(%.6g, %.6g, %.6g)" % tuple(v[:3])
    kind = env.get("kind")
    zen, sky = c("zenith", (0.9,) * 3), c("sky", (0.34,) * 3)
    gnd, nad = c("ground", (0.34,) * 3), c("nadir", (0.03,) * 3)
    se = float(env.get("sky_exponent", 4.0) or 4.0)
    ge = float(env.get("ground_exponent", 4.0) or 4.0)
    if kind == "two_color":
        body = "c = mix(%s, %s, (1.0 + s) / 2.0);" % (nad, zen)
    elif kind == "overcast":
        body = "if (s >= 0.0) c = %s * (1.0 + 2.0 * s) / 3.0; else c = %s;" % (zen, nad)
    else:
        body = ("if (s >= 0.0) c = mix(%s, %s, pow(1.0 - s, %.6g));\n"
                "  else c = mix(%s, %s, pow(1.0 - fabs(s), %.6g));" % (zen, sky, se, nad, gnd, ge))
    if any(dome):
        body += "\n  c += color(%.6g, %.6g, %.6g);" % tuple(dome)
    return ("shader OperandiGradient(output color c = 0)\n{\n"
            "  float s = sin(M_PI * (v - 0.5));\n  %s\n}\n" % body)


def takes_dome(env, finder=None):
    """Whether Octane's environment for `env` can hold a dome light's even
    light too: a colour or a gradient, not an image or the daylight."""
    if not env or not env.get("kind"):
        return not (env and (finder or textures.default()).find(env.get("image")))
    return env["kind"] != "physical" and not (finder or textures.default()).find(env.get("image"))


def environment_op(env, finder=None, dome=None):
    """An image environment as a texture; Operandi's Physically-based
    Daylight as Octane's daylight (sun direction, haze as turbidity, the
    sun disc's size, the ground's colour); a Constant as one colour all
    round; the gradients as an OSL texture with the same gradient (and its
    mean colour should Octane not compile it). dome: the radiance of the
    scene's dome lights, added where takes_dome() says so."""
    image = (finder or textures.default()).find(env.get("image")) if env else None
    if image:
        return {"op": "environment", "kind": "texture", "file": image,
                "power": float(env.get("intensity", 1.0) or 1.0)}
    if not env or not env.get("kind"):
        if dome:
            return {"op": "environment", "kind": "color", "color": list(dome), "power": 1.0}
        return {"op": "environment", "kind": "daylight"}
    power = float(env.get("intensity", 1.0))
    if env["kind"] == "physical":
        op = {"op": "environment", "kind": "daylight", "power": power}
        if env.get("sun"):
            op["sundir"] = [float(v) for v in env["sun"]]
        if env.get("haze") is not None:
            op["turbidity"] = float(env["haze"])
        if env.get("disc_size") is not None:
            op["sunSize"] = float(env["disc_size"])
        if env.get("ground_albedo"):
            op["groundColor"] = [float(c) for c in env["ground_albedo"]]
        return op
    add = [0.0, 0.0, 0.0]
    if dome:
        if power <= 0.0:        # the environment itself gives nothing
            return {"op": "environment", "kind": "color", "color": list(dome), "power": 1.0}
        add = [d / power for d in dome]
    if env["kind"] == "constant":
        colour = [float(c) + a for c, a in zip(env.get("zenith") or (1.0, 1.0, 1.0), add)]
        return {"op": "environment", "kind": "color", "color": colour, "power": power}
    colour = [c + a for c, a in zip(_mean([env.get(k) for k in ("zenith", "sky", "ground", "nadir")]), add)]
    return {"op": "environment", "kind": "color", "color": colour, "power": power,
            "osl": gradient_osl(env, add)}


def visible_environment_op(env, dome=None):
    """What the camera sees behind the scene, where that isn't what lights
    it. An environment the camera doesn't see (Operandi's "visible to
    camera" off): a black visible environment in front of it, which leaves
    lighting, reflections and refractions to the environment. dome: dome
    lights never show in Operandi's renders, so the camera gets the
    environment without them."""
    if env and env.get("visible_to_camera") is False:
        return {"op": "pluginnode", "node": "VisibleEnvironment", "nt": "NT_ENV_TEXTURE",
                "values": {"power": 0.0, "visibleEnvironmentBackplate": True}, "rtPin": "cameraEnvironment"}
    if dome:
        seen = (environment_op(env) if env and env.get("kind") else
                {"op": "environment", "kind": "color", "color": [0.0, 0.0, 0.0], "power": 1.0})
        return dict(seen, node="VisibleEnvironment")
    return {"op": "droppins", "node": "VisibleEnvironment"}


def sun_light(snap):
    """The id (str) of the light that is the daylight's sun: Octane's
    daylight has its own sun, so that light isn't sent again."""
    env = snap.get("environment") or {}
    if env.get("kind") == "physical" and env.get("sun_light") is not None and not env.get("image"):
        return str(env["sun_light"])
    return None


# -- lights (qkLiveBridge scene.py light_ops, from Operandi's light values) --

def _columns(m, order):
    """Matrix rows with the rotation columns rearranged: order lists, for each
    new column, (old column index, sign)."""
    return [[row[c] * s for c, s in order] + list(row[3:]) for row in m]


def _unscaled(m):
    """Matrix rows with rotation columns of length 1, and those lengths."""
    lengths = [math.sqrt(sum(row[c] ** 2 for row in m)) or 1.0 for c in range(3)]
    return [[row[c] / lengths[c] for c in range(3)] + list(row[3:]) for row in m], lengths


# Octane's light from an emission's `power`, measured in Octane 2027.1
# (30 December 2026, linear renders of a grey floor): all of a light gives
# off 7 * power, a directional light lights a surface with pi * power and,
# with Surface Brightness on, a surface has the radiance `power`.
OCTANE_FLUX_PER_POWER = 7.0
# A volumetric spotlight's middle against a point light of the same power
# (it falls 2 % short at 20 degrees and is 6 % over at 120).
VOLUME_SPOT_GAIN = 4.57


def light_power(light, size=None):
    """Octane's `power` for an Operandi light. Its Intensity is W/sr for a
    point, spot and photometric light, W/sr/m2 for an area and a cylinder,
    W/m2 for a directional one. size: the glowing surface in m2."""
    intensity = float(light.get("intensity", 1.0))
    kind = light.get("kind")
    if kind == "directional":
        return intensity / math.pi
    if kind in ("area", "cylinder"):
        return intensity * math.pi * size / OCTANE_FLUX_PER_POWER
    return intensity * 4.0 * math.pi / OCTANE_FLUX_PER_POWER


def surface_brightness(e, light):
    """Surface Brightness turned on for a light: `power` is then the
    surface's own radiance, whatever its size."""
    intensity = float(light.get("intensity", 1.0))
    if light.get("kind") in ("area", "cylinder"):
        e["emission"]["power"] = intensity
    elif light.get("kind") in ("point", "photometric", "spot"):
        e["emission"]["power"] = intensity / (math.pi * e.get("radius", 1.0) ** 2)


def volume_spot(e):
    """A spot as Octane's volumetric spotlight, for its throw distance,
    barn doors and medium."""
    e["kind"] = "VOLSPOT"
    e["emission"]["power"] /= VOLUME_SPOT_GAIN


# Operandi's lights shine down their -Z; what Octane aims along -Y (IES
# files, spotlights) or lays along Y (tubes): new Y = old Z, new Z = -old Y.
_Z_TO_Y = ((0, 1), (2, 1), (1, -1))


# Light kinds with a shape in Octane that Operandi's renders don't have while
# the camera doesn't see the light: the shape reflects other lights' light
# (measured: a 1 x 1 m area light near a point light, the floor 3.6 % too
# bright). The light's own shine and its reflections stay.
HIDDEN_SHAPES = ("point", "photometric", "spot", "area", "cylinder")


def light_entry(light, finder=None, physical=True):
    """One `lights` item for an Operandi light (scene snapshot), or None for
    a kind Octane gets no light for. physical False: a light from a scene
    made with Octane's plug-in, whose Intensity is Octane's power already."""
    kind = light.get("kind")
    if kind == "mesh" and light.get("mesh") is not None:
        return _coloured(mesh_lights.entry(light), light)
    if not light.get("world"):
        return None
    m = octane_matrix(light["world"])
    e = {"id": str(light["id"])}
    glow = None
    if kind == "portal":
        e.update(kind="PORTAL", matrix=m,
                 size=[float(light.get("width", 1.0)), float(light.get("height", 1.0))],
                 disk=bool(light.get("ellipse")))
        return e
    if kind == "area":
        m, scale = _unscaled(m)
        # Octane's analytic quad and disk shine along +Z: half a turn about X
        for row in m:
            row[1] = -row[1]
            row[2] = -row[2]
        e["kind"] = "DISK" if light.get("ellipse") else "QUAD"
        e["size"] = [float(light.get("width", 1.0)) * scale[0],
                     float(light.get("height", 1.0)) * scale[1]]
        glow = e["size"][0] * e["size"][1] * (math.pi / 4.0 if light.get("ellipse") else 1.0)
        if physical:
            # Octane's own 60 degrees would narrow it to a beam
            e["spread"], e["hardness"] = 180.0, 1.0
    elif kind == "cylinder":
        m, scale = _unscaled(m)
        m = _columns(m, _Z_TO_Y)
        e["kind"] = "TUBE"
        e["radius"] = max(0.001, float(light.get("radius", 0.05)) * (scale[0] + scale[1]) / 2.0)
        e["length"] = float(light.get("length", 1.0)) * scale[2]
        # Octane counts the two caps too
        glow = 2.0 * math.pi * e["radius"] * (e["length"] + e["radius"])
    elif kind == "directional":
        # Octane's directional light shines towards -X of its transform
        m = _columns(m, ((2, 1), (0, 1), (1, 1)))
        e["kind"] = "DIRLIGHT"
        n = math.sqrt(sum(m[i][0] ** 2 for i in range(3))) or 1.0
        e["sundir"] = [m[i][0] / n for i in range(3)]
        e["pins"] = {"dirAnalyticLightAngle": float(light.get("spread_angle", 0.0))}
    elif kind == "spot":
        m = _columns(_unscaled(m)[0] if physical else m, _Z_TO_Y)
        # a point light with a cone keeps the point's brightness exactly
        e["kind"] = "SPOT" if physical else "VOLSPOT"
        e["radius"] = max(0.005, float(light.get("radius", 0.0)))
        cone = max(0.1, min(179.0, float(light.get("cone_angle", 45.0))))
        half = cone / 2.0
        soft = max(0.0, float(light.get("soft_edge", 0.0)))
        e["cone"] = cone
        e["spot"] = {"throwDistance": 1.0,
                     "coneWidth": math.tan(math.radians(half)),
                     "hardness": max(0.0, min(1.0, 1.0 - soft / half))}
    elif kind in ("point", "photometric"):
        e["kind"] = "SPHERE"
        e["radius"] = max(0.005, float(light.get("radius", 0.0)))
        ies = (finder or textures.default()).find(light.get("ies"))
        if ies:
            # Octane reads the file's vertical 0 (down) along -Y, horizontal
            # 0 along Z and 90 along -X; Operandi along -Z, -Y and -X
            m = _columns(_unscaled(m)[0], _Z_TO_Y)
            e["ies"] = ies
    else:
        return None
    e["matrix"] = m
    e["emission"] = {"power": light_power(light, glow) if physical
                     else float(light.get("intensity", 1.0)),
                     "castShadows": bool(light.get("shadows", True))}
    _coloured(e, light)
    seen = bool(light.get("visible_to_camera", False))
    # a hidden shape still stops the light bouncing around it: a dark spot
    # on its housing (measured: 3 % of the housing beside it)
    general = 0.0 if physical and light.get("kind") in HIDDEN_SHAPES and not seen else 1.0
    e["layer"] = {"camera_visibility": seen, "shadow_visibility": False, "general_visibility": general}
    return e


def _coloured(e, light):
    colour = [float(c) for c in light.get("color") or (1.0, 1.0, 1.0)]
    if any(abs(c - 1.0) > 1e-6 for c in colour):
        e["color"] = colour
    return e


def lights_op(lights, finder=None, skip=None, plugin_ids=()):
    """The full `lights` list: lights not listed are removed in Octane.
    skip: the id of a light not to send (the daylight's sun). plugin_ids:
    the lights whose Intensity is Octane's power (the plug-in's scenes)."""
    items = [e for e in (light_entry(l, finder, str(l.get("id")) not in plugin_ids)
                         for l in lights or [])
             if e is not None and e["id"] != skip]
    items.sort(key=lambda e: e["id"])
    return {"op": "lights", "items": items}


# -- render passes (Operandi's Render Outputs as Octane render AOVs) --------

# Render Output type -> the pass name the service turns into an Octane
# render AOV ("renderPass<Name>", PROTOCOL.md `aovs`). Types Octane has no
# pass for (Alpha: the beauty carries it; material values) are left out.
PASSES = {
    "Depth": "ZDepth",
    "Shading Normal": "ShadingNormal",
    "Geometric Normal": "GeometricNormal",
    "Diffuse Shading (Total)": "Diffuse",
    "Diffuse Shading (Direct)": "DiffuseDirect",
    "Diffuse Shading (Indirect)": "DiffuseIndirect",
    "Specular Shading": "Reflection",
    "Reflection Shading": "Reflection",
    "Transparent Shading": "Refraction",
    "Subsurface Shading": "SSS",
    "Luminous Shading": "Emitters",
    "Diffuse Color": "DiffuseFilter",
    "Ambient Occlusion": "AmbientOcclusion",
    "Object Coordinates": "Position",
    "Motion Vector": "MotionVector",
    "UV Coordinates": "UvCoordinates",
    "Roughness": "Roughness",
    "Illumination (Direct)": "DiffuseDirect",
    "Illumination (Indirect)": "DiffuseIndirect",
    "Illumination (Total)": "Diffuse",
    "Segment ID": "ObjectId",
}
CRYPTOMATTE = {"Object": "CryptomatteObjectNodeName", "Material": "CryptomatteMaterialNodeName",
               "Asset": "CryptomatteObjectNode"}


def aovs_op(outputs):
    """The `aovs` op for the scene's Render Outputs: a render AOV per
    output Octane has a pass for; none turns the passes off."""
    values = {}
    for o in outputs or []:
        effect = o.get("effect")
        name = PASSES.get(effect)
        if effect == "Cryptomatte":
            name = CRYPTOMATTE.get(o.get("cryptomatte"), "CryptomatteObjectNodeName")
        if not name:
            continue
        values["renderPass" + name] = True
        if effect == "Depth" and o.get("max_depth"):
            values["Z_depth_max"] = float(o["max_depth"])
        if effect == "Ambient Occlusion" and o.get("occlusion_range"):
            values["aodist"] = float(o["occlusion_range"])
    return {"op": "aovs", "on": bool(values), "values": values}


def unmapped_outputs(outputs):
    """The Render Output types Octane gets no pass for (to say so once)."""
    return sorted({o.get("effect") for o in outputs or []
                   if o.get("effect") not in PASSES and o.get("effect") not in
                   ("Final Color", "Alpha", "Cryptomatte")})
