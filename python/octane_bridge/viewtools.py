# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Leonard Billeke
"""The render view's tools on the kit's side: the pickers (object, material,
focus, white balance), the preview sizes and clay modes of its drop-downs,
and the files the view reads (ui/view.json, ui/passes.json).

Picking needs no second Octane, as in qkLiveBridge's picker.py: a ray from
the camera the bridge sent through the clicked point, tested against the
meshes of the scene snapshot. White balance reads the clicked pixel of the
frame Octane saved and makes it neutral, as qkLiveBridge's actions.py does.
Plain Python, no numpy: Operandi's Python may not have it.
"""
import json
import math
import os
import struct
import zlib

from .exchange import write_atomic

# (label, value) of the drop-downs in kit.toml; scale as Sync.scale takes it
SCALES = (("Fit 960", "-960"), ("Fit 1280", "-1280"), ("Fit 1920", "-1920"),
          ("25 %", "0.25"), ("50 %", "0.5"), ("100 %", "1"))
CLAY = (("Normal", "normal"), ("Clay: grey", "clay"), ("Clay: colour", "color"))
PICKS = ("object", "material", "focus", "whitebalance")


def scale_value(value):
    """A preview size from the drop-down (or a number); raises ValueError."""
    v = float(value)
    if v == 0 or v > 4 or v < -16384:
        raise ValueError(value)
    return v


def scale_label(v):
    for label, value in SCALES:
        if float(value) == v:
            return value
    return str(v)


# -- the files the view reads -----------------------------------------------------

def ui_dir(root):
    return os.path.join(root, "ui")


def write_passes(root, passes):
    """ui/passes.json: [label, value] per Octane pass for the Pass drop-down."""
    items = [[p["name"], p["name"]] for p in passes] or [["Beauty", "Beauty"]]
    path = os.path.join(ui_dir(root), "passes.json")
    text = json.dumps(items)
    try:
        with open(path) as f:
            if f.read() == text:
                return False
    except OSError:
        pass
    write_atomic(path, text)
    return True


def _clock(seconds):
    try:
        s = int(round(float(seconds)))
    except (TypeError, ValueError):
        return None
    return "%02d:%02d:%02d" % (s // 3600, s // 60 % 60, s % 60)


def status_line(status, shown_pass=None):
    """The render view's status line from status.json: what it shows, how
    far the frame is, speed, time, graphics memory, geometry and size."""
    st = status or {}
    stats = st.get("stats") or {}
    line = {"viewing": shown_pass or "Beauty"}
    spp, top = st.get("spp"), st.get("maxSpp")
    if spp is not None:
        if st.get("paused"):
            line["state"] = "Paused (%d)" % spp
        elif top and spp >= top:
            line["state"] = "Complete (%d)" % spp
        else:
            line["state"] = "%d / %d" % (spp, top) if top else str(spp)
    sps = stats.get("samplesPerSecond")
    if sps is not None:
        line["msps"] = "%.2f" % (float(sps) / 1e6)
    t, left = _clock(stats.get("renderTime")), _clock(stats.get("estimatedTime"))
    if t:
        line["time"] = "%s / %s" % (t, left) if left else t
    devices = stats.get("devices") or []
    used = sum(d.get("used") or 0 for d in devices)
    total = sum(d.get("total") or 0 for d in devices)
    if total:
        # Octane reports device memory in MB (getMemoryUsage)
        line["vram"] = "%.2f / %.2f GB" % (used / 1024.0, total / 1024.0)
    if stats.get("meshes") is not None:
        line["meshes"] = stats["meshes"]
    if stats.get("triangles") is not None:
        line["tris"] = stats["triangles"]
    if st.get("width") and st.get("height"):
        line["res"] = "%d x %d" % (st["width"], st["height"])
    return line


def write_view(root, status, state):
    """ui/view.json: the service's status.json with the kit's own state
    (live, anim, scale, pass, clay) on top, the view's info file, and the
    status line under "line"."""
    doc = dict(status or {})
    doc.update(state)
    doc["line"] = status_line(status, state.get("pass"))
    text = json.dumps(doc, sort_keys=True)
    path = os.path.join(ui_dir(root), "view.json")
    try:
        with open(path) as f:
            if f.read() == text:
                return False
    except OSError:
        pass
    write_atomic(path, text)
    return True


# -- white balance --------------------------------------------------------------

def _paeth(a, b, c):
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    return b if pb <= pc else c


def png_pixel(path, u, v):
    """The (r, g, b) in 0..255 at u, v (0..1 from the top left) of an 8 or
    16 bit, grey, RGB or RGBA, non-interlaced PNG; None for any other."""
    with open(path, "rb") as f:
        data = f.read()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    at, idat, head = 8, [], None
    while at + 8 <= len(data):
        n, kind = struct.unpack(">I4s", data[at:at + 8])
        body = data[at + 8:at + 8 + n]
        if kind == b"IHDR":
            head = struct.unpack(">IIBBBBB", body)
        elif kind == b"IDAT":
            idat.append(body)
        elif kind == b"IEND":
            break
        at += 12 + n
    if head is None:
        return None
    w, h, depth, ctype, _, _, interlace = head
    channels = {0: 1, 2: 3, 4: 2, 6: 4}.get(ctype)
    if channels is None or depth not in (8, 16) or interlace:
        return None
    bpp = channels * depth // 8
    stride = w * bpp
    raw = zlib.decompress(b"".join(idat))
    x = min(w - 1, max(0, int(u * w)))
    y = min(h - 1, max(0, int(v * h)))
    prev = bytearray(stride)
    for row in range(y + 1):
        start = row * (stride + 1)
        kind = raw[start]
        line = bytearray(raw[start + 1:start + 1 + stride])
        for i in range(stride):
            a = line[i - bpp] if i >= bpp else 0
            b = prev[i]
            c = prev[i - bpp] if i >= bpp else 0
            if kind == 1:
                line[i] = (line[i] + a) & 255
            elif kind == 2:
                line[i] = (line[i] + b) & 255
            elif kind == 3:
                line[i] = (line[i] + (a + b) // 2) & 255
            elif kind == 4:
                line[i] = (line[i] + _paeth(a, b, c)) & 255
        prev = line
    px = prev[x * bpp:(x + 1) * bpp]
    vals = [px[i * depth // 8] for i in range(channels)]     # the high byte at 16 bit
    if channels <= 2:
        return (vals[0],) * 3
    return tuple(vals[:3])


def _linear(c8):
    c = c8 / 255.0
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def white_balance(current, rgb8):
    """rgb8 is the displayed pixel (sRGB, already balanced with `current`):
    the white balance that makes it neutral, its largest part 1."""
    lin = [_linear(c) for c in rgb8]
    peak = max(lin) or 1.0
    new = [max(1e-4, current[i] * lin[i] / peak) for i in range(3)]
    top = max(new)
    return [c / top for c in new]


# -- picking ----------------------------------------------------------------------

def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _norm(a):
    n = math.sqrt(_dot(a, a)) or 1.0
    return (a[0] / n, a[1] / n, a[2] / n)


def camera_ray(cam, render, u, v):
    """Origin and direction through u, v (0..1 from the top left) for the
    camera the bridge sends (scene snapshot form: world rows, row 3 the
    position, row 2 the back; fov in horizontal degrees)."""
    rows = cam["world"]
    right, up, back, pos = (tuple(r[:3]) for r in rows[:4])
    fwd = (-back[0], -back[1], -back[2])
    w, h = float(render.get("width", 1920)), float(render.get("height", 1080))
    aspect = w / h if h else 1.0
    sx, sy = 2.0 * u - 1.0, 1.0 - 2.0 * v
    if cam.get("projection") == "orthographic":
        half = float(cam.get("ortho_width") or 1.0) / 2.0
        o = tuple(pos[i] + right[i] * sx * half + up[i] * sy * half / aspect for i in range(3))
        return o, _norm(fwd)
    t = math.tan(math.radians(float(cam.get("fov", 40.0))) / 2.0)
    d = tuple(fwd[i] + right[i] * sx * t + up[i] * sy * t / aspect for i in range(3))
    return pos, _norm(d)


def _to_world(m, p):
    return (p[0] * m[0][0] + p[1] * m[1][0] + p[2] * m[2][0] + m[3][0],
            p[0] * m[0][1] + p[1] * m[1][1] + p[2] * m[2][1] + m[3][1],
            p[0] * m[0][2] + p[1] * m[1][2] + p[2] * m[2][2] + m[3][2])


def _slab(o, d, lo, hi):
    t0, t1 = 0.0, float("inf")
    for i in range(3):
        if abs(d[i]) < 1e-12:
            if o[i] < lo[i] or o[i] > hi[i]:
                return False
            continue
        a, b = (lo[i] - o[i]) / d[i], (hi[i] - o[i]) / d[i]
        if a > b:
            a, b = b, a
        t0, t1 = max(t0, a), min(t1, b)
        if t0 > t1:
            return False
    return True


def _triangle(o, d, a, b, c):
    e1, e2 = _sub(b, a), _sub(c, a)
    p = _cross(d, e2)
    det = _dot(e1, p)
    if abs(det) < 1e-12:
        return None
    inv = 1.0 / det
    s = _sub(o, a)
    bu = _dot(s, p) * inv
    if bu < 0.0 or bu > 1.0:
        return None
    q = _cross(s, e1)
    bv = _dot(d, q) * inv
    if bv < 0.0 or bu + bv > 1.0:
        return None
    t = _dot(e2, q) * inv
    return t if t > 1e-6 else None


def pick(meshes, origin, direction):
    """The nearest hit among `meshes` (snapshot meshes with points, polygons,
    tags and world): {"id", "name", "tag", "depth"} or None."""
    best = None
    for m in meshes:
        if not m.get("visible", True) or "points" not in m or not m.get("world"):
            continue
        pts = [_to_world(m["world"], p) for p in m["points"]]
        if not pts:
            continue
        lo = tuple(min(p[i] for p in pts) for i in range(3))
        hi = tuple(max(p[i] for p in pts) for i in range(3))
        if not _slab(origin, direction, lo, hi):
            continue
        tags = m.get("tags") or []
        for k, poly in enumerate(m["polygons"]):
            for j in range(1, len(poly) - 1):
                t = _triangle(origin, direction, pts[poly[0]], pts[poly[j]], pts[poly[j + 1]])
                if t is not None and (best is None or t < best["depth"]):
                    best = {"id": m["id"], "name": m.get("name", m["id"]),
                            "tag": tags[k] if k < len(tags) else "Default", "depth": t}
    return best


def focus_depth(cam, origin, direction, t):
    """A hit t along the ray as the distance along the camera's axis."""
    back = cam["world"][2]
    fwd = _norm((-back[0], -back[1], -back[2]))
    return t * _dot(direction, fwd)
