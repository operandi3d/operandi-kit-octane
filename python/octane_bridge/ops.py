# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Protocol ops (PROTOCOL.md) from a host-neutral scene snapshot.

The snapshot is plain data (see SNAPSHOT in PROTOCOL.md); in Operandi the
kit API 2 scene reader fills it. The maths is qkLiveBridge's scene.py
without the Modo channel reads.
"""
import math

from . import textures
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
            op[theirs] = mat[ours]
    return op


def _mean(colours):
    cs = [c for c in colours if c]
    if not cs:
        return [1.0, 1.0, 1.0]
    return [sum(float(c[i]) for c in cs) / len(cs) for i in range(3)]


def gradient_osl(env):
    """An OSL texture for Octane's texture environment with Operandi's
    gradient (environment.rs color_at_height): the height s is the sine of
    the elevation, from the environment's spherical v (0 at the nadir, 1 at
    the zenith). Provisional until checked in Octane."""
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
    return ("shader OperandiGradient(output color c = 0)\n{\n"
            "  float s = sin(M_PI * (v - 0.5));\n  %s\n}\n" % body)


def environment_op(env, finder=None):
    """An image environment as a texture; Operandi's Physically-based
    Daylight as Octane's daylight (sun direction, haze as turbidity, the
    sun disc's size, the ground's colour); a Constant as one colour all
    round; the gradients as an OSL texture with the same gradient (and its
    mean colour should Octane not compile it)."""
    image = (finder or textures.default()).find(env.get("image")) if env else None
    if image:
        return {"op": "environment", "kind": "texture", "file": image,
                "power": float(env.get("intensity", 1.0) or 1.0)}
    if not env or not env.get("kind"):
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
    if env["kind"] == "constant":
        colour = [float(c) for c in env.get("zenith") or (1.0, 1.0, 1.0)]
        return {"op": "environment", "kind": "color", "color": colour, "power": power}
    colour = _mean([env.get(k) for k in ("zenith", "sky", "ground", "nadir")])
    return {"op": "environment", "kind": "color", "color": colour, "power": power,
            "osl": gradient_osl(env)}


def visible_environment_op(env):
    """An environment the camera doesn't see (Operandi's "visible to
    camera" off): a black visible environment in front of it, which leaves
    lighting, reflections and refractions to the environment."""
    if env and env.get("visible_to_camera") is False:
        return {"op": "pluginnode", "node": "VisibleEnvironment", "nt": "NT_ENV_TEXTURE",
                "values": {"power": 0.0}, "rtPin": "visibleEnvironment"}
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


# Kinds the bridge doesn't send yet: a mesh light's glow and the dome.
SKIPPED_LIGHTS = ("mesh", "dome")


def light_entry(light, finder=None):
    """One `lights` item for an Operandi light (scene snapshot), or None for
    a kind Octane gets no light for. Operandi's lights shine down their
    local -Z, as Modo's: the turns are the Modo kit's."""
    kind = light.get("kind")
    if kind in SKIPPED_LIGHTS or not light.get("world"):
        return None
    m = octane_matrix(light["world"])
    e = {"id": str(light["id"])}
    if kind == "portal":
        e.update(kind="PORTAL", matrix=m,
                 size=[float(light.get("width", 1.0)), float(light.get("height", 1.0))],
                 disk=bool(light.get("ellipse")))
        return e
    if kind == "area":
        # Octane's analytic quad and disk shine along +Z: half a turn about X
        for row in m:
            row[1] = -row[1]
            row[2] = -row[2]
        e["kind"] = "DISK" if light.get("ellipse") else "QUAD"
        e["size"] = [float(light.get("width", 1.0)), float(light.get("height", 1.0))]
    elif kind == "cylinder":
        e["kind"] = "TUBE"
        e["radius"] = max(0.001, float(light.get("radius", 0.05)))
        e["length"] = float(light.get("length", 1.0))
    elif kind == "directional":
        # Octane's directional light shines towards -X of its transform
        m = _columns(m, ((2, 1), (0, 1), (1, 1)))
        e["kind"] = "DIRLIGHT"
        n = math.sqrt(sum(m[i][0] ** 2 for i in range(3))) or 1.0
        e["sundir"] = [m[i][0] / n for i in range(3)]
        e["pins"] = {"dirAnalyticLightAngle": float(light.get("spread_angle", 0.0))}
    elif kind == "spot":
        # the volumetric spotlight shines along its -Y: new Y = old Z, new Z = -old Y
        m = _columns(m, ((0, 1), (2, 1), (1, -1)))
        e["kind"] = "VOLSPOT"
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
            e["ies"] = ies
    else:
        return None
    e["matrix"] = m
    e["emission"] = {"power": float(light.get("intensity", 1.0)),
                     "castShadows": bool(light.get("shadows", True))}
    colour = [float(c) for c in light.get("color") or (1.0, 1.0, 1.0)]
    if any(abs(c - 1.0) > 1e-6 for c in colour):
        e["color"] = colour
    e["layer"] = {"camera_visibility": bool(light.get("visible_to_camera", False)),
                  "shadow_visibility": False, "general_visibility": 1.0}
    return e


def lights_op(lights, finder=None, skip=None):
    """The full `lights` list: lights not listed are removed in Octane.
    skip: the id of a light not to send (the daylight's sun)."""
    items = [e for e in (light_entry(l, finder) for l in lights or [])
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
