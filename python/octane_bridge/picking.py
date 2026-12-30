# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Picking in the render view without stopping Operandi.

The pickers used to ask Operandi for the geometry of every shown mesh on
each click and test every triangle in world space, on Operandi's turn: a
scene of a million triangles hung the app (practical test, 2026-12-10).

Now the shapes the live link reads anyway are kept here, by revision (an
instance shares its source's shape), as flat arrays in the mesh's own
space with a box per run of CHUNK triangles. A click turns the ray into
each mesh's space instead of moving its points, skips meshes and chunks
the ray misses, and runs on a thread of its own; the answer comes back to
Operandi's turn through operandi.post. The idea follows qkLiveBridge's
picker.py (cached triangles, the ray against bounds first).
"""
import threading
from array import array

from .viewtools import _slab, _triangle

CHUNK = 256


def _inverse(m):
    """The inverse of a row-vector world matrix (rows 0-2 the axes, row 3
    the position), or None for a flat one."""
    a, b, c = m[0][:3], m[1][:3], m[2][:3]
    det = (a[0] * (b[1] * c[2] - b[2] * c[1]) - a[1] * (b[0] * c[2] - b[2] * c[0])
           + a[2] * (b[0] * c[1] - b[1] * c[0]))
    if abs(det) < 1e-18:
        return None
    i = 1.0 / det
    inv = [
        [(b[1] * c[2] - b[2] * c[1]) * i, (a[2] * c[1] - a[1] * c[2]) * i, (a[1] * b[2] - a[2] * b[1]) * i],
        [(b[2] * c[0] - b[0] * c[2]) * i, (a[0] * c[2] - a[2] * c[0]) * i, (a[2] * b[0] - a[0] * b[2]) * i],
        [(b[0] * c[1] - b[1] * c[0]) * i, (a[1] * c[0] - a[0] * c[1]) * i, (a[0] * b[1] - a[1] * b[0]) * i],
    ]
    t = m[3][:3]
    pos = tuple(-(t[0] * inv[0][k] + t[1] * inv[1][k] + t[2] * inv[2][k]) for k in range(3))
    return inv, pos


def _point(inv, pos, p):
    return tuple(p[0] * inv[0][k] + p[1] * inv[1][k] + p[2] * inv[2][k] + pos[k] for k in range(3))


def _vector(inv, d):
    return tuple(d[0] * inv[0][k] + d[1] * inv[1][k] + d[2] * inv[2][k] for k in range(3))


class Shape:
    """One mesh's triangles in its own space."""

    def __init__(self, points, polygons, tags):
        self.pts = array("d")
        for p in points:
            self.pts.extend((float(p[0]), float(p[1]), float(p[2])))
        self.tris = array("l")
        self.poly = array("l")      # the polygon of each triangle (its tag)
        for k, poly in enumerate(polygons):
            for j in range(1, len(poly) - 1):
                self.tris.extend((poly[0], poly[j], poly[j + 1]))
                self.poly.append(k)
        self.tags = list(tags or [])
        self.boxes = []             # (lo, hi, first triangle, end)
        count = len(self.poly)
        for first in range(0, count, CHUNK):
            end = min(count, first + CHUNK)
            lo, hi = [float("inf")] * 3, [float("-inf")] * 3
            for t in range(first * 3, end * 3):
                v = self.tris[t] * 3
                for i in range(3):
                    x = self.pts[v + i]
                    if x < lo[i]:
                        lo[i] = x
                    if x > hi[i]:
                        hi[i] = x
            self.boxes.append((tuple(lo), tuple(hi), first, end))
        if self.boxes:
            self.lo = tuple(min(b[0][i] for b in self.boxes) for i in range(3))
            self.hi = tuple(max(b[1][i] for b in self.boxes) for i in range(3))
        else:
            self.lo = self.hi = None

    def _vertex(self, v):
        v *= 3
        return (self.pts[v], self.pts[v + 1], self.pts[v + 2])

    def hit(self, o, d):
        """The nearest (t, polygon) along o + t d, in this space, or None."""
        if self.lo is None or not _slab(o, d, self.lo, self.hi):
            return None
        best = None
        for lo, hi, first, end in self.boxes:
            if not _slab(o, d, lo, hi):
                continue
            for k in range(first, end):
                t3 = k * 3
                t = _triangle(o, d, self._vertex(self.tris[t3]), self._vertex(self.tris[t3 + 1]),
                              self._vertex(self.tris[t3 + 2]))
                if t is not None and (best is None or t < best[0]):
                    best = (t, self.poly[k])
        return best

    def tag(self, polygon):
        return self.tags[polygon] if polygon < len(self.tags) else "Default"


def shape_key(m):
    rev = m.get("revision")
    return ("rev", rev) if rev is not None else ("id", m["id"])


class Picker:
    """The shapes of the scene's meshes, kept from the snapshots the live
    link reads, and picks against them."""

    def __init__(self):
        self.raw = {}       # key -> (points, polygons, tags) not built yet
        self.shapes = {}    # key -> Shape
        self.lock = threading.Lock()

    def keep(self, snap):
        """Keeps the geometry in `snap` (meshes with points); drops shapes
        no mesh of a full snapshot uses any more."""
        meshes = snap.get("meshes") or []
        with self.lock:
            for m in meshes:
                if "points" in m:
                    key = shape_key(m)
                    if key not in self.shapes:
                        self.raw[key] = (m["points"], m.get("polygons") or [], m.get("tags") or [])
            used = {shape_key(m) for m in meshes}
            for store in (self.raw, self.shapes):
                for key in [k for k in store if k not in used]:
                    del store[key]

    def missing(self, meshes):
        """Ids of shown meshes whose shape isn't kept."""
        with self.lock:
            return [m["id"] for m in meshes if m.get("visible", True) and m.get("world")
                    and shape_key(m) not in self.shapes and shape_key(m) not in self.raw]

    def _shape(self, key):
        with self.lock:
            shape = self.shapes.get(key)
            raw = None if shape is not None else self.raw.pop(key, None)
        if raw is not None:
            shape = Shape(*raw)
            with self.lock:
                self.shapes[key] = shape
        return shape

    def pick(self, meshes, origin, direction):
        """The nearest hit among `meshes` (snapshot meshes: id, name,
        revision, world, visible): {"id", "name", "tag", "depth"} or None.
        Depth is along `direction` in world units, as viewtools.pick."""
        best = None
        for m in meshes:
            if not m.get("visible", True) or not m.get("world"):
                continue
            shape = self._shape(shape_key(m))
            if shape is None:
                continue
            inv = _inverse(m["world"])
            if inv is None:
                continue
            o = _point(inv[0], inv[1], origin)
            d = _vector(inv[0], direction)
            hit = shape.hit(o, d)
            # t is the same along the mapped ray: o + t d maps back to
            # origin + t direction
            if hit is not None and (best is None or hit[0] < best["depth"]):
                best = {"id": m["id"], "name": m.get("name", m["id"]),
                        "tag": shape.tag(hit[1]), "depth": hit[0]}
        return best
