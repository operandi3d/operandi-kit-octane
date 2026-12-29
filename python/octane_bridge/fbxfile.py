# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""The bridge's OBJ meshes as small binary FBX files, for an ORBX.

An ORBX packs its files as they are, and an OBJ is text: a mesh takes four
to five times the room it needs. A binary FBX holds the same points, UVs,
normals and material tags as zlib-compressed arrays, and Octane reads it as
a geometry archive. One mesh per file, in metres, Y up, in the item's own
space, its materials in the order of the OBJ's `usemtl` lines."""
import array
import os
import struct
import sys
import zlib

VERSION = 7400
MAGIC = b"Kaydara FBX Binary  \x00\x1a\x00"
# what every FBX SDK writes for the fixed file time below: readers check them
FILE_ID = bytes((0x28, 0xb3, 0x2a, 0xeb, 0xb6, 0x24, 0xcc, 0xc2, 0xbf, 0xc8, 0xb0, 0x2a, 0xa9, 0x2b, 0xfc, 0xf1))
FILE_TIME = b"1970-01-01 10:00:00:000"
FOOT_ID = bytes((0xfa, 0xbc, 0xab, 0x09, 0xd0, 0xc8, 0xd4, 0x66, 0xb1, 0x76, 0xfb, 0x83, 0x1c, 0xf7, 0x26, 0x7e))
FOOT_END = bytes((0xf8, 0x5a, 0x8c, 0x6a, 0xde, 0xf5, 0xd9, 0x7e, 0xec, 0xe9, 0x0c, 0xe3, 0x75, 0x8f, 0x29, 0x0b))

GEOMETRY, MODEL, MATERIAL = 1000, 2000, 3000     # object ids


class Unreadable(ValueError):
    """An OBJ this can't carry over whole: it stays an OBJ."""


def read_obj(lines):
    """The bridge's own OBJ (objfile.to_obj) as flat arrays: points, uvs,
    normals (float), corners (point index, a polygon's last one inverted as
    FBX has it), uv and normal index per corner, material index per polygon,
    and the material names."""
    points, uvs, normals = array.array("d"), array.array("d"), array.array("d")
    corners, uv_at, normal_at, materials = (array.array("i") for _ in range(4))
    names, now = [], 0
    for line in lines:
        kind, _, rest = line.partition(" ")
        if kind == "f":
            for corner in rest.split():
                parts = corner.split("/")
                corners.append(int(parts[0]) - 1)
                if len(parts) > 1 and parts[1]:
                    uv_at.append(int(parts[1]) - 1)
                if len(parts) > 2 and parts[2]:
                    normal_at.append(int(parts[2]) - 1)
            corners[-1] = ~corners[-1]
            materials.append(now)
        elif kind == "v":
            points.extend(map(float, rest.split()))
        elif kind == "vt":
            uvs.extend(map(float, rest.split()))
        elif kind == "vn":
            normals.extend(map(float, rest.split()))
        elif kind == "usemtl":
            name = rest.strip()
            if name not in names:
                names.append(name)
            now = names.index(name)
        elif line.strip():
            raise Unreadable("a line %r" % line[:40].strip())    # vertex maps in a header, say
    if not materials:
        raise Unreadable("no polygons")
    if len(uv_at) not in (0, len(corners)) or len(normal_at) not in (0, len(corners)):
        raise Unreadable("corners without a UV or a normal")
    return {"points": points, "uvs": uvs, "normals": normals, "corners": corners, "uv_at": uv_at,
            "normal_at": normal_at, "materials": materials, "names": names or ["Default"]}


# -- the binary format: a node is a name, its properties and its nodes -------------

def _prop(value):
    if isinstance(value, bool):
        return b"C" + struct.pack("<?", value)
    if isinstance(value, int):
        return b"L" + struct.pack("<q", value)
    if isinstance(value, float):
        return b"D" + struct.pack("<d", value)
    if isinstance(value, str):
        data = value.encode("utf-8")
        return b"S" + struct.pack("<I", len(data)) + data
    if isinstance(value, bytes):
        return b"R" + struct.pack("<I", len(value)) + value
    if isinstance(value, Int32):
        return b"I" + struct.pack("<i", value.value)
    if sys.byteorder != "little":
        value = array.array(value.typecode, value)
        value.byteswap()
    data = zlib.compress(value.tobytes(), 9)
    return value.typecode.encode("ascii") + struct.pack("<III", len(value), 1, len(data)) + data


class Int32:
    def __init__(self, value):
        self.value = value


def _node(name, props=(), nodes=None, at=0):
    """The bytes of a node that starts at byte `at` of the file."""
    label = name.encode("ascii")
    data = b"".join(_prop(p) for p in props)
    out = [label, data]
    end = at + 13 + len(label) + len(data)
    if nodes is not None:
        for n in nodes:
            part = _node(*n, at=end)
            out.append(part)
            end += len(part)
        out.append(b"\x00" * 13)
        end += 13
    return struct.pack("<IIIB", end, len(props), len(data), len(label)) + b"".join(out)


def _p(name, kind, sub, *values):
    return ("P", (name, kind, sub, "") + values)


def _layer(kind, version, name, *arrays):
    return (kind, (Int32(0),), [("Version", (Int32(version),)), ("Name", (name,))] + list(arrays))


def _nodes(mesh, name):
    i32 = Int32
    layers, used = [], []

    def add(kind, *rest):
        layers.append(_layer(kind, *rest))
        used.append(("LayerElement", (), [("Type", (kind,)), ("TypedIndex", (i32(0),))]))

    if mesh["normal_at"]:
        add("LayerElementNormal", 101, "", ("MappingInformationType", ("ByPolygonVertex",)),
            ("ReferenceInformationType", ("IndexToDirect",)), ("Normals", (mesh["normals"],)),
            ("NormalsIndex", (mesh["normal_at"],)))
    if mesh["uv_at"]:
        add("LayerElementUV", 101, "UVMap", ("MappingInformationType", ("ByPolygonVertex",)),
            ("ReferenceInformationType", ("IndexToDirect",)), ("UV", (mesh["uvs"],)),
            ("UVIndex", (mesh["uv_at"],)))
    one = len(mesh["names"]) == 1
    add("LayerElementMaterial", 101, "", ("MappingInformationType", ("AllSame" if one else "ByPolygon",)),
        ("ReferenceInformationType", ("IndexToDirect",)),
        ("Materials", (array.array("i", [0]) if one else mesh["materials"],)))
    geometry = ("Geometry", (GEOMETRY, name + "\x00\x01Geometry", "Mesh"), [
        ("GeometryVersion", (i32(124),)), ("Vertices", (mesh["points"],)),
        ("PolygonVertexIndex", (mesh["corners"],))] + layers + [
        ("Layer", (i32(0),), [("Version", (i32(100),))] + used)])
    model = ("Model", (MODEL, name + "\x00\x01Model", "Mesh"),
             [("Version", (i32(232),)), ("Properties70", (), []), ("Shading", (True,)),
              ("Culling", ("CullingOff",))])
    materials = [("Material", (MATERIAL + i, n + "\x00\x01Material", ""),
                  [("Version", (i32(102),)), ("ShadingModel", ("Lambert",)), ("MultiLayer", (i32(0),)),
                   ("Properties70", (), [])]) for i, n in enumerate(mesh["names"])]
    kinds = [("GlobalSettings", 1), ("Geometry", 1), ("Model", 1), ("Material", len(materials))]
    links = [("C", ("OO", MODEL, 0)), ("C", ("OO", GEOMETRY, MODEL))]
    links += [("C", ("OO", MATERIAL + i, MODEL)) for i in range(len(materials))]
    axis = [("UpAxis", 1), ("UpAxisSign", 1), ("FrontAxis", 2), ("FrontAxisSign", 1), ("CoordAxis", 0),
            ("CoordAxisSign", 1), ("OriginalUpAxis", -1), ("OriginalUpAxisSign", 1)]
    # the unit in centimetres: the points are metres
    unit = [_p(n, "double", "Number", 100.0) for n in ("UnitScaleFactor", "OriginalUnitScaleFactor")]
    return [
        ("FBXHeaderExtension", (), [("FBXHeaderVersion", (i32(1003),)), ("FBXVersion", (i32(VERSION),)),
                                    ("EncryptionType", (i32(0),)), ("Creator", ("Operandi Octane bridge",))]),
        ("FileId", (FILE_ID,)), ("CreationTime", (FILE_TIME.decode(),)), ("Creator", ("Operandi Octane bridge",)),
        ("GlobalSettings", (), [("Version", (i32(1000),)), ("Properties70", (), [
            _p(n, "int", "Integer", i32(v)) for n, v in axis] + unit)]),
        ("Documents", (), [("Count", (i32(1),)), ("Document", (1, "", "Scene"), [("RootNode", (0,))])]),
        ("References", (), []),
        ("Definitions", (), [("Version", (i32(100),)), ("Count", (i32(sum(c for _, c in kinds)),))] + [
            ("ObjectType", (k,), [("Count", (i32(c),))]) for k, c in kinds]),
        ("Objects", (), [geometry, model] + materials),
        ("Connections", (), links),
        ("Takes", (), [("Current", ("",))]),
    ]


def to_fbx(mesh, name):
    """The file's bytes for read_obj()'s mesh."""
    out = bytearray(MAGIC + struct.pack("<I", VERSION))
    for n in _nodes(mesh, name):
        out += _node(*n, at=len(out))
    out += b"\x00" * 13 + FOOT_ID + b"\x00" * 4
    out += b"\x00" * ((-len(out)) % 16 or 16)
    out += struct.pack("<I", VERSION) + b"\x00" * 120 + FOOT_END
    return bytes(out)


def convert(obj_path, name):
    with open(obj_path, encoding="utf-8") as f:
        return to_fbx(read_obj(f), name)


SMALLEST = 16384         # bytes: below, an FBX's own frame eats what it saves


def compact(root, rels):
    """{OBJ: FBX} for the bridge's mesh files worth it, both relative to the
    bridge folder `root`. An OBJ's name is its content's, so an FBX already
    beside it is the right one. One this can't carry over stays out."""
    out = {}
    for rel in sorted(set(r for r in rels if r and r.endswith(".obj"))):
        path = os.path.join(root, rel)
        small = rel[:-4] + ".fbx"
        target = os.path.join(root, small)
        try:
            if os.path.getsize(path) < SMALLEST:
                continue
            if not os.path.exists(target):
                data = convert(path, "Mesh")
                with open(target + ".tmp", "wb") as f:
                    f.write(data)
                os.replace(target + ".tmp", target)
        except (OSError, Unreadable):
            continue
        out[rel] = small
    return out
