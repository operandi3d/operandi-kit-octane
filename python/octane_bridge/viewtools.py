# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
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

from .exchange import newest_frame, write_atomic

# (label, value) of the drop-downs in kit.toml; scale as Sync.scale takes it
SCALES = (("Fit 960", "-960"), ("Fit 1280", "-1280"), ("Fit 1920", "-1920"),
          ("25 %", "0.25"), ("50 %", "0.5"), ("100 %", "1"))
CLAY = (("Normal", "normal"), ("Clay: grey", "clay"), ("Clay: colour", "color"))
PICKS = ("object", "material", "focus", "whitebalance", "matte")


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
    """The view's files (ui/). kit.toml names them under {cache}, so with
    the bridge folder moved (OPERANDI_OCTANE_DIR) they stay there: else the
    Render View showed nothing while Octane rendered (#41)."""
    from .exchange import cache_dir, default_dir
    if os.path.normcase(os.path.abspath(root)) == os.path.normcase(os.path.abspath(default_dir())):
        root = cache_dir()
    return os.path.join(root, "ui")


def write_passes(root, passes, shown=None):
    """ui/passes.json: Octane's passes for the view's pass row (label and
    value: the pass's name) and the one shown, in the form Operandi's
    [[view.choice]] file takes ({"items": [{"label", "value"}], "current"})."""
    names = [p["name"] for p in passes] or ["Beauty"]
    items = {"items": [{"label": n, "value": n} for n in names],
             "current": shown if shown in names else names[0]}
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
    from . import versions
    warning = versions.problem(st, versions.shipped_service())
    if warning:
        line["warning"] = warning
    return line


# The status line while Octane doesn't answer.
NOT_RUNNING = "Octane isn't running"
# ... and while it runs with the live link off.
LINK_OFF = "Live link off"


def write_view(root, status, state, alive=True, idle=NOT_RUNNING):
    """ui/view.json: the service's status.json with the kit's own state
    (live, anim, scale, pass, clay) on top, the view's info file, and the
    status line under "line". alive False: Octane doesn't answer, and its
    last numbers (samples, meshes, size) may be of another scene."""
    doc = dict(status or {})
    doc.update(state)
    doc["line"] = status_line(status, state.get("pass")) if alive else \
        {"viewing": state.get("pass") or "Beauty", "state": idle}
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


# -- the picture the view shows ---------------------------------------------------
#
# The view reads ui/frame.bmp, not Octane's out/frame.bmp: a copy of
# Octane's frame while it belongs to the live scene, else a black picture
# with a play symbol (live link off, the service gone, or a frame from
# before this session's scene arrived). Octane's last picture of another
# scene is never shown as if it were this one. A BMP because the service
# writes Octane's render buffer as it is, without compressing it (a PNG
# took 80 ms at 960 x 540 and about 1 s at 4K, the buffer copy 1 to 9 ms);
# the view picks the file's format by its extension, so it is always .bmp.

IDLE_SIDE = 960


def _png(width, height, rows):
    """An 8-bit grey PNG from `rows` (bytes, one per line)."""
    def chunk(kind, body):
        return (struct.pack(">I", len(body)) + kind + body
                + struct.pack(">I", zlib.crc32(kind + body) & 0xffffffff))
    raw = b"".join(b"\x00" + r for r in rows)
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def bmp(width, height, rgba):
    """A 32-bit BMP of `rgba` (R, G, B, A bytes a pixel, the bottom row
    first, as Octane's render buffer is): a BITMAPV4 header whose channel
    masks say the bytes' order, so no pixel is moved."""
    head = struct.pack("<IiiHHIIiiII", 108, width, height, 1, 32, 3, width * height * 4,
                       2835, 2835, 0, 0)
    head += struct.pack("<IIIII", 0xFF, 0xFF00, 0xFF0000, 0xFF000000, 0x73524742) + b"\0" * 48
    offset = 14 + len(head)
    return b"BM" + struct.pack("<IHHI", offset + len(rgba), 0, 0, offset) + head + rgba


def _grey_rgba(rows):
    """RGBA bytes, the bottom row first, from grey `rows` (top first)."""
    out = []
    for r in reversed(rows):
        line = bytearray(len(r) * 4)
        line[0::4] = r
        line[1::4] = r
        line[2::4] = r
        line[3::4] = b"\xff" * len(r)
        out.append(bytes(line))
    return b"".join(out)


def idle_bmp(width=960, height=540):
    """idle_png's picture as a BMP, for the view."""
    width, height = max(16, int(width)), max(16, int(height))
    return bmp(width, height, _grey_rgba(_idle_rows(width, height)))


def idle_png(width=960, height=540):
    width, height = max(16, int(width)), max(16, int(height))
    return _png(width, height, _idle_rows(width, height))


def _idle_rows(width, height):
    """Black, with a play symbol (a ring and a triangle) in the middle, as
    icons/play_big.svg draws it. Only the symbol's square is worked out
    pixel by pixel (2 x 2 samples a pixel), the rest is plain black."""
    width, height = max(16, int(width)), max(16, int(height))
    r = max(8.0, min(width, height) * 0.09)        # the ring's radius
    cx, cy = width / 2.0, height / 2.0
    ring = max(1.5, r * 0.06)
    # the triangle of the icon (20 x 20 box, centre 10, 10), scaled to r
    k = r / 9.2
    tri = [(cx + (x - 10) * k, cy + (y - 10) * k) for x, y in ((8, 6.2), (14.2, 10), (8, 13.8))]

    def inside_tri(x, y):
        (x1, y1), (x2, y2), (x3, y3) = tri
        d1 = (x - x2) * (y1 - y2) - (x1 - x2) * (y - y2)
        d2 = (x - x3) * (y2 - y3) - (x2 - x3) * (y - y3)
        d3 = (x - x1) * (y3 - y1) - (x3 - x1) * (y - y1)
        return not ((d1 < 0 or d2 < 0 or d3 < 0) and (d1 > 0 or d2 > 0 or d3 > 0))

    x0, x1 = int(cx - r - ring - 2), int(cx + r + ring + 3)
    y0, y1 = int(cy - r - ring - 2), int(cy + r + ring + 3)
    black = bytes(width)
    rows = []
    for y in range(height):
        if y < y0 or y >= y1:
            rows.append(black)
            continue
        line = bytearray(width)
        for x in range(max(0, x0), min(width, x1)):
            hit = 0
            for sx, sy in ((0.25, 0.25), (0.75, 0.25), (0.25, 0.75), (0.75, 0.75)):
                px, py = x + sx, y + sy
                d = math.hypot(px - cx, py - cy)
                if abs(d - r) <= ring / 2.0 or inside_tri(px, py):
                    hit += 1
            line[x] = 232 * hit // 4
        rows.append(bytes(line))
    return rows


def idle_size(status):
    """The idle picture's size: the shape Octane last rendered, its longer
    side IDLE_SIDE; 16:9 when nothing is known."""
    st = status or {}
    w, h = st.get("width") or 0, st.get("height") or 0
    if w <= 0 or h <= 0:
        return IDLE_SIDE, IDLE_SIDE * 9 // 16
    f = IDLE_SIDE / float(max(w, h))
    return max(16, int(w * f)), max(16, int(h * f))


def frame_current(status, live, alive, since_gen):
    """True when Octane's frame belongs to the live scene: the live link is
    on, the service runs, and the frame was saved after the batch that
    started this session (since_gen)."""
    if not live or not alive or not status:
        return False
    return (status.get("frameGen") or 0) >= (since_gen or 0)


def _link(src, target):
    """`target` as a second name of `src` (a hard link; the service replaces
    its file by renaming a new one over it, so the view keeps this frame
    until the next). False where the file system has no hard links."""
    tmp = target + ".lnk"
    try:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        try:
            os.remove(tmp)
        except OSError:
            pass
        os.link(src, tmp)
        os.replace(tmp, target)
        return True
    except OSError:
        return False


def write_display(root, current, status=None):
    """ui/frame.bmp: Octane's frame when `current`, else the idle picture.
    Copies only when Octane's frame changed; returns True when it wrote."""
    target = os.path.join(ui_dir(root), "frame.bmp")
    stamp = os.path.join(ui_dir(root), "frame.src")
    src = newest_frame(os.path.join(root, "out"))
    if current:
        try:
            mark = "frame %s %s %s" % (os.path.basename(src), os.path.getmtime(src),
                                       os.path.getsize(src))
        except OSError:
            return False
    else:
        w, h = idle_size(status)
        mark = "idle %dx%d" % (w, h)
    try:
        with open(stamp) as f:
            if f.read() == mark and os.path.isfile(target):
                return False
    except OSError:
        pass
    if current and src.endswith(".bmp") and _link(src, target):
        # the service's BMP as it is, linked, not copied: at 4K a copy would
        # write 33 MB a frame a second time
        write_atomic(stamp, mark)
        return True
    if current:
        try:
            with open(src, "rb") as f:
                data = f.read()
        except OSError:
            return False
        if not data.startswith(b"BM"):
            # an older service's PNG: decoded here, slowly, as a fallback
            picture = png_rgba(data)
            if picture is None:
                return False
            w, h, rgba = picture
            data = bmp(w, h, rgba)
    else:
        data = idle_bmp(w, h)
    write_atomic(target, data)
    write_atomic(stamp, mark)
    return True


# -- white balance --------------------------------------------------------------

def _paeth(a, b, c):
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    return b if pb <= pc else c


def _png_rows(data, last=None):
    """(width, height, channels, depth, rows) of an 8 or 16 bit, grey, RGB
    or RGBA, non-interlaced PNG, its rows unfiltered (top first; up to row
    `last` when given); None for any other file."""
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
    prev = bytearray(stride)
    rows = []
    for row in range(h if last is None else min(h, last + 1)):
        start = row * (stride + 1)
        kind = raw[start]
        line = bytearray(raw[start + 1:start + 1 + stride])
        if kind == 2:
            line = bytearray((x + y) & 255 for x, y in zip(line, prev))
        elif kind:
            for i in range(stride):
                a = line[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                if kind == 1:
                    line[i] = (line[i] + a) & 255
                elif kind == 3:
                    line[i] = (line[i] + (a + b) // 2) & 255
                elif kind == 4:
                    line[i] = (line[i] + _paeth(a, b, c)) & 255
        rows.append(line)
        prev = line
    return w, h, channels, depth, rows


def png_rgba(data):
    """(width, height, rgba) of a PNG: R, G, B, A bytes, the bottom row
    first, as bmp() wants them; None when _png_rows can't read it."""
    got = _png_rows(data)
    if got is None:
        return None
    w, h, channels, depth, rows = got
    step = depth // 8
    out = []
    for line in reversed(rows):
        px = line[::step] if step > 1 else line            # the high byte at 16 bit
        rgba = bytearray(w * 4)
        if channels >= 3:
            for k in range(3):
                rgba[k::4] = px[k::channels]
        else:
            for k in range(3):
                rgba[k::4] = px[0::channels]
        rgba[3::4] = px[channels - 1::channels] if channels in (2, 4) else b"\xff" * w
        out.append(bytes(rgba))
    return w, h, b"".join(out)


def _bmp_pixel(data, u, v):
    """(r, g, b) at u, v of a 24 or 32 bit uncompressed or bitfield BMP."""
    offset, = struct.unpack("<I", data[10:14])
    size, w, h, _, bits, comp = struct.unpack("<IiiHHI", data[14:34])
    if bits not in (24, 32) or comp not in (0, 3):
        return None
    masks = (0xFF0000, 0xFF00, 0xFF)                       # BI_RGB: B, G, R in memory
    if comp == 3:
        masks = struct.unpack("<III", data[54:66]) if size >= 52 else \
            struct.unpack("<III", data[14 + size:26 + size])
    bpp = bits // 8
    stride = (w * bpp + 3) & ~3
    x = min(w - 1, max(0, int(u * w)))
    y = min(abs(h) - 1, max(0, int(v * abs(h))))
    row = abs(h) - 1 - y if h > 0 else y                  # bottom-up unless h < 0
    at = offset + row * stride + x * bpp
    value = int.from_bytes(data[at:at + bpp], "little")

    def channel(mask):
        if not mask:
            return 0
        shift = (mask & -mask).bit_length() - 1
        top = mask >> shift
        return ((value & mask) >> shift) * 255 // top

    return tuple(channel(m) for m in masks)


def png_pixel(path, u, v):
    """The (r, g, b) in 0..255 at u, v (0..1 from the top left) of Octane's
    frame: an 8 or 16 bit, grey, RGB or RGBA, non-interlaced PNG, or the
    service's BMP; None for any other."""
    with open(path, "rb") as f:
        data = f.read()
    if data[:2] == b"BM":
        return _bmp_pixel(data, u, v)
    head = _png_rows(data, last=0)
    if head is None:
        return None
    w, h = head[0], head[1]
    y = min(h - 1, max(0, int(v * h)))
    w, h, channels, depth, rows = _png_rows(data, last=y)
    x = min(w - 1, max(0, int(u * w)))
    bpp = channels * depth // 8
    px = rows[y][x * bpp:(x + 1) * bpp]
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
