# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Light linking: which lights light an object, the Light Linking panel.

Octane links lights by their light pass ID (1-20, the Octane Light panel's
Light Pass ID), the sun and the environment: an object's layer has a light
pass mask with one bit each (checked in Octane 2027: the object layer's
lightPassMask pin, bits Sunlight, Environment, Light pass 1..20, all on by
default). The panel edits the mask of the selected objects and keeps it in
a tag on each (`octaneLightLink`, the mask as a number), so it saves with
the scene; the live link sends it as the object layer's lightPassMask.
"""
TAG = "octaneLightLink"
PASS_COUNT = 20

# (key, label, bit, section)
FIELDS = (("sun", "Sunlight", 0, "Sun and Environment"),
          ("environment", "Environment", 1, "Sun and Environment")) + tuple(
    ("pass%d" % n, "Light Pass %d" % n, n + 1, "Light Passes") for n in range(1, PASS_COUNT + 1))
KEYS = tuple(f[0] for f in FIELDS)
ALL = (1 << len(FIELDS)) - 1


def parse(values):
    """The mask from the panel's switches (text, as a button sends them);
    a switch not given stays on. Raises ValueError(key)."""
    mask = ALL
    for key, _label, bit, _section in FIELDS:
        if key not in values or values[key] is None:
            continue
        low = str(values[key]).strip().lower()
        if low not in ("true", "false", "1", "0", "yes", "no", "on", "off"):
            raise ValueError(key)
        if low not in ("true", "1", "yes", "on"):
            mask &= ~(1 << bit)
    return mask


def switches(mask):
    """The panel's switches for a mask."""
    return {key: bool(mask & (1 << bit)) for key, _label, bit, _section in FIELDS}


def decode(text):
    """The kept mask, or None (every light)."""
    try:
        mask = int(str(text or "").strip())
    except ValueError:
        return None
    return mask & ALL if 0 <= mask < ALL else None


def encode(mask):
    return "" if mask is None or mask & ALL == ALL else str(mask & ALL)


def describe(mask):
    if mask is None or mask & ALL == ALL:
        return "lit by every light"
    on = [label for _key, label, bit, _section in FIELDS if mask & (1 << bit)]
    off = [label for _key, label, bit, _section in FIELDS if not mask & (1 << bit)]
    if not on:
        return "lit by no light"
    if len(off) < len(on):
        return "not lit by " + ", ".join(off)
    return "lit only by " + ", ".join(on)
