# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Render snapshots, and a kept one laid over Octane's picture up to a line
(Compare in the render view).

A kit draws nothing in Operandi's window, so the comparison is a picture:
the snapshot's side and Octane's side in one ui/frame.bmp, written again
when Octane has a new frame or the line moves. Snapshots are PNG files in
SNAPSHOTS, so they outlast the scene, the session and the cache folder.
Rows are kept as Octane has them: R, G, B, A bytes, the bottom row first.
Plain Python, no numpy: Operandi's Python may not have it.
"""
import json
import operator
import os
import re
import struct
import zlib

from . import viewtools
from .exchange import newest_frame, write_atomic

SNAPSHOTS = "~/Documents/Octane Renders/Snapshots"
DIRECTIONS = ("Left / Right", "Top / Bottom")
NONE = "(no snapshots)"
NEWEST = "Newest"
LINE = b"\xff\xff\xff\xff"
EDGE = b"\x00\x00\x00\xff"


# -- reading Octane's frame -------------------------------------------------------

def _shared_head(f):
    """(seq, width, height, where the pixels start) of the frame a shared
    file (Operandi's docs/KITS.md, "Shared frames") holds, or None."""
    f.seek(0)
    head = f.read(32)
    if len(head) < 32 or head[:4] != b"OPKF":
        return None
    seq, slot = struct.unpack("<QI", head[8:20])
    capacity, = struct.unpack("<Q", head[24:32])
    if not seq or slot > 1:
        return None
    start = 64 + slot * (32 + capacity)
    f.seek(start)
    own = f.read(32)
    if len(own) < 32:
        return None
    w, h, flags = struct.unpack("<III", own[:12])
    if struct.unpack("<Q", own[16:24])[0] != seq or not w or not h or w * h * 4 > capacity \
            or not flags & 1:
        return None
    return seq, w, h, start + 32


def _shared_path(root):
    return os.path.join(root, "out", "frame.shm")


def _mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return None


def _source(root):
    """Octane's newest frame: the shared one, unless the service had to go
    the slower PNG way after it."""
    shared, plain = _shared_path(root), newest_frame(os.path.join(root, "out"))
    if _mtime(shared) is None:
        return plain
    if plain.endswith(".png") and (_mtime(plain) or 0) > _mtime(shared):
        return plain
    return shared


def frame_mark(root):
    """Changes with every frame of Octane's; cheap (no pixels are read)."""
    path = _source(root)
    if path.endswith(".shm"):
        try:
            with open(path, "rb") as f:
                head = _shared_head(f)
            if head:
                return "%s %d %d" % (path, head[0], os.stat(path).st_ino)
        except OSError:
            pass
        path = newest_frame(os.path.join(root, "out"))
    return "%s %s" % (path, _mtime(path))


def frame(root):
    """(width, height, rgba) of Octane's frame now, or None."""
    path = _source(root)
    if path.endswith(".shm"):
        for _ in range(3):
            try:
                with open(path, "rb") as f:
                    head = _shared_head(f)
                    if head is None:
                        break
                    seq, w, h, at = head
                    f.seek(at)
                    rgba = f.read(w * h * 4)
                    f.seek(8)
                    now, = struct.unpack("<Q", f.read(8))
            except (OSError, struct.error):
                break
            # the slot is written again two frames later: then read anew
            if len(rgba) == w * h * 4 and now < seq + 2:
                return w, h, rgba
        path = newest_frame(os.path.join(root, "out"))
    return read_picture(path)


def read_picture(path):
    """(width, height, rgba) of a PNG or of the service's BMP; None for
    anything else and for a missing file."""
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return None
    try:
        if data[:2] != b"BM":
            return viewtools.png_rgba(data)
        offset, = struct.unpack("<I", data[10:14])
        _, w, h, _, bits, comp = struct.unpack("<IiiHHI", data[14:34])
        if bits != 32 or comp != 3 or h <= 0 or struct.unpack("<I", data[54:58])[0] != 0xFF:
            return None
        rgba = data[offset:offset + w * h * 4]
        return (w, h, rgba) if len(rgba) == w * h * 4 else None
    except (struct.error, zlib.error, IndexError, ValueError):
        return None


# -- the snapshots ------------------------------------------------------------------

def folder():
    return os.path.expanduser(SNAPSHOTS)


def names():
    """The kept snapshots' names, the newest first."""
    try:
        found = [n for n in os.listdir(folder()) if n.lower().endswith(".png") and n[0] != "."]
    except OSError:
        return []
    found.sort(key=lambda n: (_mtime(os.path.join(folder(), n)) or 0, n), reverse=True)
    return [n[:-4] for n in found]


def path_of(name):
    return os.path.join(folder(), name + ".png")


def free_name(wanted=""):
    """`wanted` as a file name, else "Snapshot"; with a number that no
    kept snapshot has yet when it has none of its own or is taken."""
    base = re.sub(r'[\\/:*?"<>|{}\x00-\x1f]+', " ", str(wanted or ""))
    base = " ".join(base.split()).strip(" .")[:80].strip()
    taken = {n.lower() for n in names()}
    if base and base.lower() not in taken and base not in (NEWEST, NONE):
        return base
    base = base or "Snapshot"
    k = 1
    while ("%s %d" % (base, k)).lower() in taken:
        k += 1
    return "%s %d" % (base, k)


def png(width, height, rgba):
    """An 8-bit RGBA PNG; `rgba` with the bottom row first."""
    def chunk(kind, body):
        return (struct.pack(">I", len(body)) + kind + body
                + struct.pack(">I", zlib.crc32(kind + body) & 0xffffffff))
    stride = width * 4
    view = memoryview(rgba)
    packer = zlib.compressobj(1)
    body = []
    for y in range(height - 1, -1, -1):
        body.append(packer.compress(b"\x00"))
        body.append(packer.compress(view[y * stride:(y + 1) * stride]))
    body.append(packer.flush())
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", b"".join(body)) + chunk(b"IEND", b""))


def keep(root, name=""):
    """Writes Octane's frame as a snapshot; its name, or None without one."""
    picture = frame(root)
    if picture is None:
        return None
    name = free_name(name)
    write_atomic(path_of(name), png(*picture))
    return name


# -- the comparison -------------------------------------------------------------------

def fitted(picture, width, height):
    """`picture` at width x height, whole and in its own shape, on black:
    snapshots of another preview size line up with Octane's frame."""
    w, h, rgba = picture
    if (w, h) == (width, height):
        return rgba
    scale = min(width / float(w), height / float(h))
    iw, ih = min(width, max(1, round(w * scale))), min(height, max(1, round(h * scale)))
    left, low = (width - iw) // 2, (height - ih) // 2
    pixels = memoryview(rgba).cast("I")
    columns = [min(w - 1, int((i + 0.5) * w / iw)) for i in range(iw)]
    take = operator.itemgetter(*columns) if iw > 1 else lambda row: (row[columns[0]],)
    pack = struct.Struct("=%dI" % iw).pack
    before, after = EDGE * left, EDGE * (width - iw - left)
    out, last, line = [EDGE * (width * low)], None, b""
    for j in range(ih):
        y = min(h - 1, int((j + 0.5) * h / ih))
        if y != last:
            last, line = y, before + pack(*take(pixels[y * w:(y + 1) * w])) + after
        out.append(line)
    out.append(EDGE * (width * (height - ih - low)))
    return b"".join(out)


def composed(kept, now, width, height, position, direction):
    """Both rgba pictures in one: `kept` left of (or above) the line at
    `position` (0..1), `now` beyond it. The line is white between black."""
    stride = width * 4
    kept, now = memoryview(kept), memoryview(now)
    position = min(1.0, max(0.0, position))
    if direction == 1:
        # the rows lie bottom first: Octane's side comes first
        cut = height - int(round(position * height))
        out = [now[:cut * stride], kept[cut * stride:]]
        whole = bytearray(b"".join(out))
        if 0 < cut < height:
            for y, colour in ((cut - 2, EDGE), (cut - 1, LINE), (cut, LINE), (cut + 1, EDGE)):
                if 0 <= y < height:
                    whole[y * stride:(y + 1) * stride] = colour * width
        return bytes(whole)
    cut = int(round(position * width))
    if cut <= 0:
        return bytes(now)
    if cut >= width:
        return bytes(kept)
    a, b = max(0, cut - 2), min(width, cut + 2)
    line = (EDGE + LINE + LINE + EDGE)[(a - cut + 2) * 4:(b - cut + 2) * 4]
    a, b = a * 4, b * 4
    out = []
    for at in range(0, stride * height, stride):
        out += (kept[at:at + a], line, now[at + b:at + stride])
    return b"".join(out)


class Compare:
    """What the render view compares: on or off, with which snapshot (NEWEST
    follows the last one kept), where the line is and how it runs."""

    def __init__(self):
        self.on = False
        self.snapshot = NEWEST
        self.position = 0.5
        self.direction = 0
        self._kept = None       # (file mark, width, height, rgba) as last fitted
        self.shown = False      # ui/frame.bmp is the comparison now

    def name(self):
        """The snapshot compared with, or None when there is none."""
        kept = names()
        if self.snapshot in kept:
            return self.snapshot
        return kept[0] if kept else None

    def _fitted(self, name, width, height):
        path = path_of(name)
        mark = (path, _mtime(path))
        if self._kept is None or self._kept[:3] != (mark, width, height):
            picture = read_picture(path)
            if picture is None:
                return None
            self._kept = (mark, width, height, fitted(picture, width, height))
        return self._kept[3]

    def forget(self):
        """Turned off: the pictures needn't stay in memory."""
        self._kept, self.shown = None, False

    def write(self, root):
        """ui/frame.bmp as the comparison; False when there is nothing to
        compare (the view then shows Octane's frame as always)."""
        self.shown = False
        name = self.name() if self.on else None
        if name is None:
            return False
        target = os.path.join(viewtools.ui_dir(root), "frame.bmp")
        stamp = os.path.join(viewtools.ui_dir(root), "frame.src")
        mark = json.dumps(["compare", frame_mark(root), name, _mtime(path_of(name)),
                           round(self.position, 4), self.direction])
        try:
            with open(stamp) as f:
                self.shown = f.read() == mark and os.path.isfile(target)
        except OSError:
            pass
        if self.shown:
            return True
        now = frame(root)
        if now is None:
            return False
        width, height, rgba = now
        kept = self._fitted(name, width, height)
        if kept is None:
            return False
        write_atomic(target, viewtools.bmp(width, height, composed(
            kept, rgba, width, height, self.position, self.direction)))
        # write_display then knows the file isn't Octane's frame any more
        write_atomic(stamp, mark)
        self.shown = True
        return True


def write_list(root, compare):
    """ui/snapshots.json: the view's Compare With drop-down."""
    kept = names()
    items = [NEWEST] + kept if kept else [NONE]
    current = compare.snapshot if compare.snapshot in kept else items[0]
    text = json.dumps({"items": [{"label": n, "value": n} for n in items], "current": current})
    path = os.path.join(viewtools.ui_dir(root), "snapshots.json")
    try:
        with open(path) as f:
            if f.read() == text:
                return False
    except OSError:
        pass
    write_atomic(path, text)
    return True
