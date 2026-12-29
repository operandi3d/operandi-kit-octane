# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Octane's settings pages (pages.py) in Operandi's normal Properties.

Operandi's Render item takes no sections of a kit, so the values are an
item's: one "Octane Settings" item (`[[item]]` "settings") holds a value per
field of the pages, saved with the scene and undone like every item value.
`[[properties]]` sections show them in tabs, one per page.

While the scene has that item it is what counts; the render camera's tag
(pages.Store) stays a copy, and is all there is without the item.

kit.toml's tables are made from its own panels, so a field looks the same
in both places (`python3 -m octane_bridge.settings_item` in python/, checked
by a test)."""

from . import pages, viewtools

KIND = "octane_bridge.settings"

# How the item shows in the 3D view: a kit's item can draw only a dashed box
# (its own drawing needs a kit API 4 worker), so a Locator under it draws a
# solid disc. Its Redirect hands a click on the disc to the settings item,
# and as its child it moves along when that is moved.
DISC_TAG = "octaneSettingsDisc"
DISC_NAME = "Octane Settings Disc"
RADIUS = 0.25       # metres
# Style Replace and Solid are a Locator's defaults: setting them again is refused.
DISC_CHANNELS = (("drawShape", "Custom"), ("isShape", "Circle"), ("isAxis", "Y"), ("isRadius", str(RADIUS)),
                 ("drawOptions", "true"), ("fill", "User"), ("fillColor", "1,0.35,0.05"))
BEGIN, END = "# --- Octane settings item (begin)", "# --- Octane settings item (end)"

# The Kernel panel's fields that aren't in pages.FIELDS but in the view values
KERNEL_TYPE, CLAY = "kernelType", "clayMode"
VIEW_KEYS = {KERNEL_TYPE: ("kernel", pages.KERNEL_TYPES),
             CLAY: ("clay", tuple(v for _, v in viewtools.CLAY))}
TABS = {"kernel": "Kernel", "imager": "Imager", "passes": "Passes", "environment": "Environment"}
COUNT_MOST = 1000000    # a count's range where the panel names none


def find(kit_items):
    """The settings item in a snapshot's `kit_items`, or None. A second
    one (a duplicate) is ignored."""
    return next((i for i in kit_items or () if i.get("kind") == KIND), None)


def _same(a, b):
    return a == b and isinstance(a, bool) == isinstance(b, bool)


def to_pages(values, before=None):
    """The item's values as the pages' values. A SPARSE field at its default
    is left out unless `before` has it: Octane keeps its own default."""
    out = {}
    for page, fields in pages.FIELDS.items():
        given = {f[0]: values[f[0]] for f in fields if f[0] in values}
        kept = pages.keep(page, (before or {}).get(page), given)
        if any(not _same(v, pages._default(page, k)) or k in pages.SPARSE for k, v in kept.items()):
            out[page] = kept
    return out


def to_view(values):
    """The kernel type and clay mode the item's choices stand for."""
    out = {}
    for key, (name, words) in VIEW_KEYS.items():
        i = values.get(key)
        if isinstance(i, int) and 0 <= i < len(words):
            out[name] = words[i]
    return out


def from_settings(settings):
    """Every value of the item for the kit's settings (pages and view)."""
    out = {}
    for page, defaults in pages.defaults().items():
        out.update(defaults)
        out.update({k: v for k, v in (settings.get(page) or {}).items() if k in defaults})
    view = settings.get(pages.VIEW) or {}
    for key, (name, words) in VIEW_KEYS.items():
        out[key] = words.index(view[name]) if view.get(name) in words else 0
    return out


def changes(now, wanted):
    """[(key, text for item.channel)] that make `now` the wanted values."""
    return [(k, _text(v)) for k, v in wanted.items() if k not in now or not _same(now[k], v)]


def _text(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    return repr(value) if isinstance(value, float) else str(value)


# ------------------------------------------------------------ kit.toml


def _fields(panel, page):
    known = set(pages.keys(page)) | (set(VIEW_KEYS) if page == "kernel" else set())
    return [f for f in panel["field"] if f["key"] in known]


def _look(field):
    from .materials import _toml_value
    look = {k: field[k] for k in ("kind", "choices", "default", "min", "max", "hint") if k in field}
    if field["kind"] == "count":
        look.setdefault("max", COUNT_MOST)
    return ["%s = %s" % (k, _toml_value(v)) for k, v in look.items()]


def manifest_tables(panels):
    """The `[[item]]` and its `[[properties]]` for kit.toml, from the
    manifest's panels ({id: panel})."""
    from .materials import _toml_value as toml
    lines = ["# Octane's settings in Properties (made by `python3 -m octane_bridge.settings_item`",
             "# from the panels above; edit there).", "",
             "[[item]]", 'name = "settings"', 'label = "Octane Settings"', "size = [%s, 0.001, %s]" % (2 * RADIUS, 2 * RADIUS), ""]
    fields = [(page, f) for page in pages.PAGES for f in _fields(panels[page], page)]
    labels = [f["label"] for _, f in fields]
    for page, f in fields:
        # the Kit Item tab lists all pages in one: a label twice says which
        label = f["label"]
        if labels.count(label) > 1:
            label = "%s (%s)" % (label, f["section"])
        lines += ["[[item.field]]", "key = %s" % toml(f["key"]), "label = %s" % toml(label)] + _look(f) + [""]
    for page in pages.PAGES:
        sections = {}
        for f in _fields(panels[page], page):
            sections.setdefault(f["section"], []).append(f)
        for n, (section, rows) in enumerate(sections.items()):
            lines += ["[[properties]]", 'target = "item:%s"' % KIND, "tab = %s" % toml(TABS[page]),
                      "label = %s" % toml(section), ""]
            for f in rows:
                lines += ["[[properties.field]]", "channel = %s" % toml(f["key"]),
                          "label = %s" % toml(f["label"])] + _look(f) + [""]
            if n == len(sections) - 1:
                lines += ["[[properties.button]]", 'label = "Octane Defaults"',
                          'command = "octane_bridge.settings page:%s action:reset"' % page,
                          'hint = "Every value of this tab back to Octane\'s own"', ""]
    lines += ["[[properties]]", 'target = "item:camera"', 'label = "Octane"', "",
              "[[properties.button]]", 'label = "Octane Settings"',
              'command = "octane_bridge.settingsItem"',
              'hint = "Selects the scene\'s Octane Settings item, and adds it when there is none"', "",
              "[[menu]]", 'path = "Octane/Settings in Properties"',
              'command = "octane_bridge.settingsItem"']
    return "\n".join(lines)


def write_manifest(path):
    """Put the tables into kit.toml between the marker lines."""
    import tomllib
    with open(path) as f:
        text = f.read()
    head, rest = text.split(BEGIN + "\n", 1)
    _, tail = rest.split(END, 1)
    panels = {p["id"]: p for p in tomllib.loads(head)["panel"]}
    with open(path, "w") as f:
        f.write(head + BEGIN + "\n" + manifest_tables(panels) + "\n" + END + tail)


if __name__ == "__main__":
    import os
    write_manifest(os.path.join(os.path.dirname(__file__), "..", "..", "kit.toml"))
