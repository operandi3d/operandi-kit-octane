# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""The self test: did what the live link sent arrive in Octane?

The kit sends the `selftest` op with what Octane should have (Sync.expect:
objects with their mesh keys, lights, Replicator scatters); the service
looks and writes out/selftest.json. report() turns that into lines, as
qkLiveBridge's selftest.py does for Modo.
"""
import json
import os

FILE = "selftest.json"


def op(expect, gen):
    return {"op": "selftest", "gen": gen, "expect": expect}


def read(out_dir):
    """(document, mtime) of the last result, or (None, None)."""
    path = os.path.join(out_dir, FILE)
    try:
        mtime = os.path.getmtime(path)
        with open(path) as f:
            return json.load(f), mtime
    except (OSError, ValueError):
        return None, None


def report(doc):
    """(ok, lines) for a selftest.json document."""
    lines, bad = [], 0
    objects = doc.get("objects") or []
    lost = [o.get("id") for o in objects if not o.get("placed")]
    wrong = [o.get("id") for o in objects if o.get("placed") and not o.get("meshOk")]
    empty = [o.get("id") for o in objects if o.get("placed") and not o.get("vertices")]
    lines.append("objects: %d of %d placed" % (len(objects) - len(lost), len(objects)))
    for label, ids in (("not placed", lost), ("with another mesh", wrong), ("without vertices", empty)):
        if ids:
            bad += len(ids)
            lines.append("  %s: %s" % (label, ", ".join(str(i) for i in ids[:8])
                                       + (" ..." if len(ids) > 8 else "")))
    slots = doc.get("materials") or []
    unwired = [m for m in slots if not m.get("material")]
    lines.append("material slots: %d, %d without a material" % (len(slots), len(unwired)))
    bad += len(unwired)
    images = doc.get("images") or []
    broken = [i.get("file") or i.get("node") for i in images if not i.get("ok")]
    lines.append("images: %d, %d missing" % (len(images), len(broken)))
    for f in broken[:5]:
        lines.append("  missing: %s" % f)
    bad += len(broken)
    lights = doc.get("lights") or []
    dark = [l.get("id") for l in lights if not (l.get("exists") and l.get("emission"))]
    lines.append("lights: %d, %d incomplete" % (len(lights), len(dark)))
    bad += len(dark)
    for sc in doc.get("scatters") or []:
        ok = sc.get("exists") and sc.get("mesh") and sc.get("instances") == sc.get("expected")
        if not ok:
            bad += 1
            lines.append("  Replicator %s: %s of %s copies" % (sc.get("id"), sc.get("instances"),
                                                             sc.get("expected")))
    rt = doc.get("rt") or {}
    missing_pins = [p for p in ("camera", "environment", "mesh", "filmSettings", "kernel")
                    if not rt.get(p)]
    if missing_pins:
        bad += len(missing_pins)
        lines.append("render target without: " + ", ".join(missing_pins))
    if doc.get("rendering") is None:
        lines.append("Octane isn't rendering the bridge's render target")
        bad += 1
    errors = doc.get("errors") or []
    if errors:
        lines.append("service errors: %d, newest: %s" % (len(errors), errors[0]))
    lines.insert(0, "Self test (service %s): %s" % (doc.get("version", "?"),
                                                    "all arrived" if bad == 0 else "%d problems" % bad))
    return bad == 0, lines
