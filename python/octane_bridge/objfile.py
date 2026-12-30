# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Meshes as content-named OBJ files, the way the Octane service loads them.

From qkLiveBridge's meshes.py, rewritten for plain arrays instead of Modo's
mesh accessors: same file layout (v, vt, vn, then faces grouped by material
with `usemtl <pin>`), same naming (first 16 hex digits of the SHA-1 of the
text), so identical shapes share one file and one mesh node in Octane.
"""
import hashlib
import sys


def pin_name(tag):
    """Octane names a mesh's material pins after the OBJ usemtl names."""
    return (tag or "Default").replace(" ", "_")


def _fmt(values):
    return " ".join("%.7g" % v for v in values)


def to_obj(mesh):
    """mesh: dict with
      points    [(x, y, z)], in the item's own space, metres
      polygons  [[point index, ...]]
      tags      material tag per polygon (optional, default "Default")
      uvs       one (u, v) per polygon corner, in polygon order (optional)
      normals   one (x, y, z) per polygon corner (optional; Octane smooths
                itself when they are missing)
      cuts      [[polygon, [corner, corner, corner, ...]], ...]: Operandi's
                own triangles of a polygon, by corner within it (optional).
                Octane fills a concave polygon wrongly, over its openings
    Returns (text, material tags in file order)."""
    points = mesh["points"]
    polygons = mesh["polygons"]
    tags = mesh.get("tags") or ["Default"] * len(polygons)
    uvs = mesh.get("uvs")
    normals = mesh.get("normals")
    corners = sum(len(p) for p in polygons)
    if uvs is not None and len(uvs) != corners:
        raise ValueError("uvs: %d values for %d polygon corners" % (len(uvs), corners))
    if normals is not None and len(normals) != corners:
        raise ValueError("normals: %d values for %d polygon corners" % (len(normals), corners))
    if len(tags) != len(polygons):
        raise ValueError("tags: %d values for %d polygons" % (len(tags), len(polygons)))

    lines = ["v " + _fmt(p) for p in points]

    def indexed(values, prefix, digits):
        index, out, refs = {}, [], []
        for v in values:
            key = tuple(round(float(c), digits) for c in v)
            i = index.get(key)
            if i is None:
                i = index[key] = len(out) + 1
                out.append(prefix + " " + _fmt(key))
            refs.append(i)
        return out, refs

    vt_refs = vn_refs = None
    if uvs is not None:
        vt_lines, vt_refs = indexed(uvs, "vt", 6)
        lines += vt_lines
    if normals is not None:
        vn_lines, vn_refs = indexed(normals, "vn", 5)
        lines += vn_lines

    cuts = {int(k): corners for k, corners in mesh.get("cuts") or []}
    faces = {}
    order = []
    c = 0
    for k, (poly, tag) in enumerate(zip(polygons, tags)):
        parts = []
        for vi in poly:
            v = vi + 1
            if vt_refs is not None and vn_refs is not None:
                parts.append("%d/%d/%d" % (v, vt_refs[c], vn_refs[c]))
            elif vt_refs is not None:
                parts.append("%d/%d" % (v, vt_refs[c]))
            elif vn_refs is not None:
                parts.append("%d//%d" % (v, vn_refs[c]))
            else:
                parts.append(str(v))
            c += 1
        tag = tag or "Default"
        if tag not in faces:
            faces[tag] = []
            order.append(tag)
        cut = cuts.get(k)
        if cut:
            for i in range(0, len(cut) - 2, 3):
                faces[tag].append("f " + " ".join(parts[n] for n in cut[i:i + 3]))
        else:
            faces[tag].append("f " + " ".join(parts))
    for tag in order:
        lines.append("usemtl " + pin_name(tag))
        lines.extend(faces[tag])
    lines.append("")
    return "\n".join(lines), order


def corner_values(mesh, values):
    """`values` (one per polygon corner, in polygon order) in the order of
    to_obj's faces: grouped by material, polygons with cuts as triangles."""
    polygons = mesh["polygons"]
    tags = mesh.get("tags") or ["Default"] * len(polygons)
    cuts = {int(k): corners for k, corners in mesh.get("cuts") or []}
    if not cuts and len(set(tags)) < 2:
        return values
    groups = {}
    c = 0
    for k, (poly, tag) in enumerate(zip(polygons, tags)):
        groups.setdefault(tag or "Default", []).extend(
            values[c + n] for n in cuts.get(k) or range(len(poly)))
        c += len(poly)
    return [v for group in groups.values() for v in group]


def content_key(text):
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


def bytes_key(data):
    return hashlib.sha1(data).hexdigest()[:16]


def float_bytes(vectors):
    """(x, y, z) vectors as little-endian float32, x y z after each other:
    the points-only file the service reads with string.unpack."""
    import array
    import itertools
    a = array.array("f", itertools.chain.from_iterable(vectors))
    if sys.byteorder != "little":
        a.byteswap()
    return a.tobytes()
