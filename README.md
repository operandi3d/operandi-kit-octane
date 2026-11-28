# Octane Live Bridge (kit)

Renders the Operandi scene live in Octane Standalone (Octane X on the Mac).
Operandi stays the source of the scene; Octane keeps a live copy, renders
it and writes the picture back, and packs an ORBX on request.

Port of the Modo kit **qkLiveBridge 0.8.9** by Leonard Billeke and team
(MIT). The Octane side is the same Lua service; the Operandi side is the
engine rewritten against plain scene data.

**Status: stage 1.** The Octane service, the protocol and the Operandi-side
sync (snapshot → ops → bridge folder, with tests) are here. The live link
inside Operandi needs **kit API 2**, which is being built; until then
Operandi refuses this kit with "This kit needs kit API 2".

## Folder

| Path | What |
|---|---|
| `kit.toml` | manifest (API 2) |
| `octane/qkLiveBridge_service.lua` | the Octane side: reads batches, keeps the "qkLB ..." nodes in step, saves frames, exports ORBX (unchanged from qkLiveBridge) |
| `octane/qkLiveBridge_start.lua` | starts the service in the open Octane project |
| `python/octane_bridge/exchange.py` | the bridge folder: batches, status, heartbeat, mesh files |
| `python/octane_bridge/objfile.py` | meshes as content-named OBJ files |
| `python/octane_bridge/ops.py` | camera, film, material, environment ops from a snapshot |
| `python/octane_bridge/sync.py` | what changed since the last batch |
| `python/tests/` | `python3 -m unittest discover -s tests` from `python/` |
| `PROTOCOL.md` | the published protocol (KIT-3) |

## Octane setup

1. In Octane, Preferences: set the Scripts path to this kit's `octane`
   folder. Restart Octane once.
2. **Script > qkLiveBridge_start**. It places a hidden service node in the
   project and starts rendering "qkLB Render Target". Run it again after
   opening another Octane project.

Each user needs their own Octane licence. The kit uses only Octane's Lua
scripting API in Octane's own process; it contains no OTOY SDK code.

## Snapshot

What the API 2 scene reader hands to `Sync.collect()` (plain data):

```python
{
  "render": {"width": 1920, "height": 1080},
  "camera": {"world": rows, "focal_length": 0.05, "aperture": [0.036, 0.024],
             "film_fit": "fill", "projection": "perspective",
             "focus_distance": 4.0, "dof": False, "f_stop": 4.0, "offset": [0, 0]},
  "materials": {"<tag>": {"albedo": [r, g, b], "roughness": .4, "metallic": 0,
                          "specular": .5, "opacity": 1, "albedo_tex": "/abs/path.png"}},
  "environment": {"image": "/abs/env.exr", "intensity": 1.0},      # or None
  "meshes": [{"id": 12, "visible": True, "world": rows, "revision": 7,
              "points": [...], "polygons": [[...]], "tags": [...],
              "uvs": [...], "normals": [...]}],                      # evaluated meshes
}
```

`rows`: 4 rows, 0-2 the axes, 3 the position (row-vector convention),
metres. `uvs` and `normals` are per polygon corner. `revision` changes
whenever the mesh's shape changes; with it, unchanged shapes aren't turned
into OBJ text again.

## What API 2 must provide

Agreed with the kit API 2 work:

- a background session with a tick (about 10 per second) that runs kit
  Python on Operandi's terms;
- access to one exchange folder outside the kit (the bridge folder above);
- read access to the evaluated scene (KIT-2) and change events, enough to
  fill the snapshot;
- kit commands (`octane_bridge.live`, `.sync`, `.render`, `.export`,
  `.status`) and a kit panel with a picture element that reloads
  `out/frame.png` (KIT-4: the kit doesn't draw its own pixels).

## Not ported

- **plugin_compat** and everything that reads the official Modo Octane
  plugin (Octane overrides, plugin node trees, YT Bridge): that data comes
  from OTOY's plugin and is not ours to ship; Operandi has no such plugin.
- **The native Alembic writer** (Modo SDK plug-in): deformed meshes over
  time will go through Operandi's own `operandi-alembic` instead.
- **Render View and Compositor** as their own Qt UI: kits describe forms
  (KIT-4). The picture moves into the kit panel. The compositor goes beyond
  Modo and is raised separately.
- **The Modo procedural OSL shaders**: their patterns come from a third-party
  re-creation of Modo's textures; for Operandi they'll be generated from
  Operandi's own procedural textures instead.

Lights, replicators, animation, motion blur, render passes and ORBX export
from Operandi follow on top of API 2; the Octane service already handles
them.
