# Dependencies and licences

The kit is MIT (`LICENSE`), Copyright (c) 2026 Leonard Billeke. It is a
port of the Modo kit qkLiveBridge 0.8.9 by the same author (MIT).

The Octane-side Lua service (`octane/`) is taken over from qkLiveBridge;
the Operandi side (`python/octane_bridge`) is rewritten from the kit's own
engine against Operandi's `operandi.scene.snapshot` (kit API 2). It uses
only the Python standard library and bundles nothing else.

The kit drives Octane Standalone (Octane X on the Mac) only through
Octane's Lua scripting API in Octane's own process and contains no OTOY
SDK code; each user needs their own Octane licence.

Left out of the port: data read from OTOY's official Modo Octane plugin
(`plugin_compat`, Octane overrides, YT Bridge), the Modo SDK Alembic
plug-in, and the procedural OSL shaders derived from MoonRayForModo's
re-creation of Modo textures.

The kit is not part of Operandi: Operandi runs its Python commands and
reads the pictures and files it writes (Operandi's docs/KITS.md,
"Licences").
