# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Mesh lights and dome lights.

A mesh light makes a mesh item's shape glow (the snapshot's `mesh`). As in
Operandi's own renders the mesh then shows as the light and not as itself.
In Octane that is the mesh on an emitter material of the light's: the
`lights` item MESHLIGHT makes the material, an `objects` item with
`emitter` places the shape. The shape gets a mesh node of its own
("<key>@ml<light>"), so copies of the mesh elsewhere keep their material.

A dome light is the same light from every direction: it is added to the
environment, where Octane can add it (a colour all round, a gradient)."""

IDENTITY = [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0]]
SUFFIX = "@ml"


def entry(light):
    """The `lights` item. Its Intensity is the surface's radiance (W/sr/m2),
    which is Octane's power with Surface Brightness on."""
    return {"id": str(light["id"]), "kind": "MESHLIGHT", "matrix": IDENTITY,
            "emission": {"power": float(light.get("intensity", 1.0)), "surfaceBrightness": True,
                         # Operandi's mesh lights shine from both sides
                         "doubleSided": True, "castShadows": bool(light.get("shadows", True))},
            "layer": {"camera_visibility": bool(light.get("visible_to_camera", False)),
                      "shadow_visibility": False, "general_visibility": 1.0}}


def by_mesh(snap):
    """{mesh id: the lights that make it glow}, of the snapshot's lights."""
    out = {}
    for light in snap.get("lights") or []:
        if light.get("kind") == "mesh" and light.get("mesh") is not None:
            out.setdefault(light["mesh"], []).append(light)
    return out


def places(snap):
    """[(object id in Octane, mesh, light or None, world rows)] of every mesh
    in the snapshot: itself, or once for each light that makes it glow. The
    first light that stays where the mesh is keeps the mesh's id, so what
    moves or bends it in an animation reaches it."""
    glowing, out = by_mesh(snap), []
    for m in snap.get("meshes") or []:
        lights = glowing.get(m["id"])
        if not lights:
            out.append((str(m["id"]), m, None, m.get("world")))
            continue
        taken = False
        for light in lights:
            here = light.get("use_mesh_transform", True)
            own = here and not taken
            taken = taken or own
            out.append((str(m["id"]) if own else "ml%s" % light["id"], m, light,
                        m.get("world") if here else light.get("world")))
    return out


def radiance(lights):
    """The even light of all dome lights together [r, g, b], or None."""
    domes = [light["radiance"] for light in lights or [] if light.get("kind") == "dome" and light.get("radiance")]
    total = [sum(float(d[i]) for d in domes) for i in range(3)]
    return total if any(total) else None
