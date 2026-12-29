#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Local test without the app: sends a saved Operandi scene snapshot (with
"lxo" records, from Operandi's lxo_kept::probe test) to a running Octane
service, waits until the picture has its samples and copies it.

  python3 tools/push_snapshot.py snapshot.json out.png [--samples 256] [--scale 0.5]

The camera is the snapshot's render camera; the kernel and the plug-in's
settings come from the records, as in the live link.
"""
import json
import os
import shutil
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from octane_bridge import Exchange, Sync  # noqa: E402


def arg(name, default):
    if name in sys.argv:
        return type(default)(sys.argv[sys.argv.index(name) + 1])
    return default


def main():
    src, dest = sys.argv[1], sys.argv[2]
    with open(src) as f:
        snap = json.load(f)
    ex = Exchange()
    if not ex.service_alive():
        sys.exit("The Octane service isn't running: in Octane, Script > OperandiLiveBridge_start.")
    samples = arg("--samples", 256)
    sync = Sync(ex, scale=arg("--scale", 0.5), max_samples=samples)
    if snap.get("lxo"):
        sync.set_plugin(snap["lxo"], snap.get("lxo_kept") or {"items": len(snap["lxo"]["items"])})
    print("kernel:", sync.kernel, "plug-in materials:",
          sorted(sync.plugin.materials()) if sync.plugin else None)
    gen = sync.push(snap)
    print("sent batch", gen)
    end = time.time() + 600
    while time.time() < end:
        st = ex.status() or {}
        # this batch's own frame (gens of other senders aren't ordered with ours)
        if st.get("gen") == gen and st.get("frameGen") == gen \
                and st.get("spp", 0) >= samples:
            break
        time.sleep(0.5)
    st = ex.status() or {}
    print("samples", st.get("spp"), "errors", st.get("errors"))
    if sync.plugin and sync.plugin.missing:
        print("missing files:", sorted(sync.plugin.missing))
    shutil.copyfile(ex.frame_path, dest)
    print("picture:", dest)


if __name__ == "__main__":
    main()
