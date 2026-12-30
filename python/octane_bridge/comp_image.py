# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Image layers that move (Leo, 2026-12-15): an image file placed in the
frame at its own pixel size, with position, scale and rotation that take
keys, as in After Effects.

Octane's image layer (BLEND_IMAGE) has no placement, so an image layer
goes as a texture layer (BLEND_TEXTURE): the image as its colour and alpha
textures, black outside, and a UV transform that maps the frame onto the
image. That transform is worked out here, from the render size, the
image's size and the layer's values.
"""
import math
import struct

# The values an image layer animates, with their defaults: position in
# percent of the frame from its centre (x right, y down), scale in
# percent of the image's own size, rotation in degrees (clockwise, as AE).
PLACEMENT = (("posX", 0.0), ("posY", 0.0), ("scale", 100.0), ("rotation", 0.0))
PLACEMENT_KEYS = tuple(k for k, _ in PLACEMENT)
MIN_SCALE = 0.01      # percent: a zero scale has no inverse

# How Octane reads the transform (checked in Octane, see the service): the
# matrix maps a point of the frame (0..1, v up) to a point of the image
# (0..1, v up).
V_UP = True


def placement(layer):
    return {k: float(layer.get(k, d)) for k, d in PLACEMENT}


def project(cam, render, point):
    """(posX, posY) in percent of the frame from its centre (x right, y
    down) where the render camera sees `point` (world, metres), or None
    behind it. cam: the snapshot's camera (world rows, row 2 its back;
    fov in horizontal degrees; lens_shift in parts of the picture)."""
    rows = cam.get("world") or []
    if len(rows) < 4 or "fov" not in cam:
        return None
    pos = rows[3][:3]
    d = [point[i] - pos[i] for i in range(3)]
    local = [sum(d[i] * rows[axis][i] for i in range(3)) for axis in range(3)]
    depth = -local[2]
    if depth <= 1e-9:
        return None
    w = max(1.0, float(render.get("width", 1920)))
    h = max(1.0, float(render.get("height", 1080)))
    half = math.tan(math.radians(float(cam["fov"])) / 2.0)
    if cam.get("projection") == "orthographic":
        x = local[0] / (float(cam.get("ortho_width", 1.0)) / 2.0)
        y = local[1] / (float(cam.get("ortho_width", 1.0)) / 2.0) * w / h
    else:
        x = local[0] / (depth * half)                 # -1..1 across the width
        y = local[1] / (depth * half) * w / h         # -1..1 up the height
    shift = cam.get("lens_shift") or (0.0, 0.0)
    x -= 2.0 * float(shift[0])
    y -= 2.0 * float(shift[1])
    return x * 50.0, -y * 50.0


def follow(layer, snap):
    """The layer's position from the locator it follows (its "follow" id),
    as seen by the render camera now, or None."""
    lid = layer.get("follow")
    if lid in (None, "") or not snap:
        return None
    loc = next((l for l in snap.get("locators") or () if str(l.get("id")) == str(lid)), None)
    cam = snap.get("camera")
    if loc is None or not cam:
        return None
    return project(cam, snap.get("render") or {}, loc["world"][3][:3])


def uv_matrix(layer, frame_size, image_size=None):
    """[[a, b, tx], [c, d, ty]]: frame UV to image UV for the layer's
    placement. image_size None: the image as big as the frame."""
    W, H = (max(1.0, float(v)) for v in frame_size)
    w, h = (max(1.0, float(v)) for v in (image_size or frame_size))
    p = placement(layer)
    s = max(MIN_SCALE, p["scale"]) / 100.0
    th = math.radians(p["rotation"])
    # the image's centre in frame pixels, y down
    cx = W / 2.0 + p["posX"] / 100.0 * W
    cy = H / 2.0 + p["posY"] / 100.0 * H
    # frame pixel (y down) -> image pixel around its centre: undo the move,
    # the clockwise turn and the scale
    cos, sin = math.cos(th), math.sin(th)

    def to_image(u, v):
        x = u * W
        y = (1.0 - v) * H if V_UP else v * H
        dx, dy = x - cx, y - cy
        qx = (cos * dx + sin * dy) / s
        qy = (-sin * dx + cos * dy) / s
        iu = qx / w + 0.5
        iv = qy / h + 0.5
        return iu, (1.0 - iv) if V_UP else iv

    o = to_image(0.0, 0.0)
    ex = to_image(1.0, 0.0)
    ey = to_image(0.0, 1.0)
    # Octane reads uvTransform as image UV -> frame UV (checked in 1210m),
    # so send the inverse of the frame -> image map built above
    return _inverse([[ex[0] - o[0], ey[0] - o[0], o[0]], [ex[1] - o[1], ey[1] - o[1], o[1]]])


def _inverse(m):
    """Inverse of the 2D affine map [[a, b, tx], [c, d, ty]]."""
    (a, b, tx), (c, d, ty) = m
    det = a * d - b * c
    if abs(det) < 1e-12:
        return [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]
    ia, ib, ic, id_ = d / det, -b / det, -c / det, a / det
    return [[ia, ib, -(ia * tx + ib * ty)], [ic, id_, -(ic * tx + id_ * ty)]]


def image_size(path):
    """(width, height) of a PNG or JPEG from its header, else None."""
    try:
        with open(path, "rb") as f:
            head = f.read(32)
            if head[:8] == b"\x89PNG\r\n\x1a\n":
                return struct.unpack(">II", head[16:24])
            if head[:2] == b"\xff\xd8":
                f.seek(2)
                return _jpeg_size(f)
    except (OSError, struct.error):
        return None
    return None


def _jpeg_size(f):
    while True:
        marker = f.read(2)
        if len(marker) < 2 or marker[0] != 0xFF:
            return None
        if marker[1] in (0xD8, 0x01) or 0xD0 <= marker[1] <= 0xD7:
            continue
        length = struct.unpack(">H", f.read(2))[0]
        if 0xC0 <= marker[1] <= 0xCF and marker[1] not in (0xC4, 0xC8, 0xCC):
            h, w = struct.unpack(">xHH", f.read(5))
            return w, h
        f.seek(length - 2, 1)
