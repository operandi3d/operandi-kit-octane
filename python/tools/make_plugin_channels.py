#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Writes octane_bridge/plugin_channels.json from a dump of the channel
definitions of Octane's plug-in for the reference (item types and channel
packages, as qkOctaneCompat's plugin_definitions_v2.json has them).

Only what is needed to read the plug-in's scene files is kept: the names
and numbers of enum channels (the file stores the name, Octane wants the
number) and which channels hold angles, file paths or gradients.

  python3 tools/make_plugin_channels.py <plugin_definitions_v2.json>
"""
import json
import os
import sys


def channels(chs):
    out = {}
    for name, c in chs.items():
        e = {}
        if c.get("hint"):
            e["hint"] = {n: i for i, n in c["hint"]}
        if c.get("eval") in ("angle", "filepath", "gradstack"):
            e["eval"] = c["eval"]
        if e:
            out[name] = e
    return out


def main(path):
    with open(path) as f:
        d = json.load(f)
    out = {"types": {}, "packages": {}}
    for t, v in d["item_types"].items():
        r = channels(v["channels"])
        if r:
            out["types"][t] = r
    for p, v in d["channel_packages"].items():
        chs = v["channels"] if "channels" in v else v
        if isinstance(chs, list):
            chs = dict(chs)
        r = channels(chs)
        if r:
            out["packages"][p] = r
    dest = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "octane_bridge",
                        "plugin_channels.json")
    with open(dest, "w") as f:
        json.dump(out, f, sort_keys=True, separators=(",", ":"))
    print("%d types, %d packages -> %s" % (len(out["types"]), len(out["packages"]), dest))


if __name__ == "__main__":
    main(sys.argv[1])
