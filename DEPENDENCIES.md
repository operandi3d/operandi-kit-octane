# Dependencies and licences

The kit is GPL-3.0-or-later (`LICENSE`), Copyright (c) 2026 Leonard Billeke,
with an additional permission under section 7 (`LICENSE-EXCEPTION`): its Lua
scripts run inside Octane, which is proprietary, and the permission says that
this combination may be passed on. It is a port of the Modo kit qkLiveBridge
0.8.9 by the same author (MIT).

Versions up to and including 0.5.9 were made under the MIT licence. Copies of
those that were given out stay MIT.

The Octane-side Lua service (`octane/`) is taken over from qkLiveBridge;
the Operandi side (`python/octane_bridge`) is rewritten from the kit's own
engine against Operandi's `operandi.scene.snapshot` (kit API 2). It uses
only the Python standard library and bundles nothing else.

The kit drives Octane Standalone (Octane X on the Mac) only through
Octane's Lua scripting API in Octane's own process and contains no OTOY
SDK code; each user needs their own Octane licence.

`python/octane_bridge/plugin_channels.json` lists, for the channels of
OTOY's Octane plug-in for Modo, the names and numbers of its enum values
and which channels hold angles, file paths or gradients: the facts needed
to read the plug-in's scene files (it stores an enum by name). It was
generated (`python/tools/make_plugin_channels.py`) from a dump of the
plug-in's channel definitions taken through Modo's scripting interface;
it holds no OTOY code, labels or help text.

Left out of the port: qkOctaneCompat (`plugin_compat`), YT Bridge, the
Modo SDK Alembic plug-in, and the procedural OSL shaders derived from
MoonRayForModo's re-creation of Modo textures.

The kit is not part of Operandi: Operandi runs its Python commands and
reads the pictures and files it writes (Operandi's docs/KITS.md,
"Licences").
