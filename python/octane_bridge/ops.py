# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Leonard Billeke
"""Protocol ops (PROTOCOL.md) from a host-neutral scene snapshot.

The snapshot is plain data (see SNAPSHOT in PROTOCOL.md); in Operandi the
kit API 2 scene reader fills it. The maths is qkLiveBridge's scene.py
without the Modo channel reads.
"""
import math
import os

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


def settings_op(render, scale=0.5, max_samples=None):
    op = {"op": "settings", "res": resolution(render, scale)}
    if max_samples:
        op["maxSamples"] = int(max_samples)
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
             ("bump_tex", "bumpTex"), ("normal_tex", "normalTex"))


def material_op(tag, mat):
    """mat: albedo [r, g, b], roughness, metallic, specular, opacity and
    optional image paths albedo_tex, roughness_tex, bump_tex, normal_tex.
    Missing images are left out (Octane would stop at a missing file)."""
    op = {"op": "material", "tag": pin_name(tag), "kind": "universal"}
    for key in ("roughness", "metallic", "specular", "opacity"):
        if key in mat:
            op[key] = float(mat[key])
    if "albedo" in mat:
        op["albedo"] = [float(c) for c in mat["albedo"]]
    for ours, theirs in _TEXTURES:
        path = mat.get(ours)
        if path and os.path.isfile(path):
            op[theirs] = os.path.realpath(path)
    return op


def environment_op(env):
    if env and env.get("image") and os.path.isfile(env["image"]):
        return {"op": "environment", "kind": "texture", "file": env["image"],
                "power": float(env.get("intensity", 1.0) or 1.0)}
    return {"op": "environment", "kind": "daylight"}
