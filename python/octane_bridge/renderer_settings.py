# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Octane's settings pages (pages.py) on Operandi's Render item.

The kit declares Octane as a renderer (kit.toml `[[renderer]]`) with one
setting per field of the pages, in a tab per page. They are saved with the
scene and undone like every Render setting, and they are what counts: the
kit's panels and commands write them, the live link and F9 read them.

Scenes from before kept the values on the render camera's tag (pages.Store)
or, in test versions, on an "Octane Settings" item. Those still count under
the values changed on the Render item (`merged`) until a command of the kit
moves them there.

kit.toml's tables are made from its own panels, so a field looks the same
in both places (`python3 -m octane_bridge.renderer_settings` in python/,
checked by a test)."""

from . import ocio, pages, viewtools

NAME = "octane"
RENDERER = "octane_bridge." + NAME
SETTING = "operandi.render.rendererSetting"

# The settings item of the test versions 0.5.7 to 0.5.9 and its disc
OLD_ITEM = "octane_bridge.settings"
OLD_DISC_TAG = "octaneSettingsDisc"

BEGIN, END = "# --- Octane renderer (begin)", "# --- Octane renderer (end)"

# Values that aren't in pages.FIELDS but in the kit's view values
KERNEL_TYPE, CLAY, PREVIEW_SIZE = "kernelType", "clayMode", "previewSize"
VIEW_KEYS = {KERNEL_TYPE: ("kernel", pages.KERNEL_TYPES),
             CLAY: ("clay", tuple(v for _, v in viewtools.CLAY)),
             PREVIEW_SIZE: ("scale", tuple(float(v) for _, v in viewtools.SCALES))}
VIEW_DEFAULTS = {PREVIEW_SIZE: VIEW_KEYS[PREVIEW_SIZE][1].index(0.5)}
# Octane's colour management. Not in pages.FIELDS: it isn't pins of a node
OCIO_CONFIG, OCIO_VIEW, OCIO_LOOK, LUT, LUT_STRENGTH = "ocioConfig", "ocioView", "ocioLook", "lutFile", "lutStrength"
COLOR = {OCIO_CONFIG: "", OCIO_VIEW: "", OCIO_LOOK: "", LUT: "", LUT_STRENGTH: 1.0}
# Only F9 reads this one, from its job
APPLY_IMAGER = "applyImager"
TABS = {"kernel": "Kernel", "imager": "Imager", "passes": "Passes", "environment": "Environment"}
COUNT_MOST = 1000000    # a count's range where the panel names none


def read(operandi):
    """{key: value} of the open scene's Octane settings, every one of them,
    or None when Operandi can't say (the kit's renderer isn't there)."""
    ask = getattr(operandi, "query", None)
    if ask is None:
        return None
    try:
        rows = ask(SETTING, renderer=RENDERER)
        return {r["key"]: r["value"] for r in rows} if isinstance(rows, list) else None
    except (operandi.CommandError, KeyError, TypeError):
        return None


def old_item(kit_items):
    """The test versions' settings item in a snapshot's `kit_items`, or None."""
    return next((i for i in kit_items or () if i.get("kind") == OLD_ITEM), None)


def same(a, b):
    return a == b and isinstance(a, bool) == isinstance(b, bool)


def merged(values, old):
    """The Render item's values over the ones an older kit kept (`old`,
    flat as from from_settings): a value at its default leaves the old one."""
    if not old:
        return dict(values)
    default = from_settings({})
    return {k: old[k] if k in old and k in default and same(v, default[k]) else v for k, v in values.items()}


def to_pages(values, before=None):
    """The values as the pages' values. A SPARSE field at its default is
    left out unless `before` has it: Octane keeps its own default."""
    out = {}
    for page, fields in pages.FIELDS.items():
        given = {f[0]: values[f[0]] for f in fields if f[0] in values}
        kept = pages.keep(page, (before or {}).get(page), given)
        if any(not same(v, pages._default(page, k)) or k in pages.SPARSE for k, v in kept.items()):
            out[page] = kept
    return out


def to_view(values):
    """The kernel type, clay mode and preview size the choices stand for."""
    out = {}
    for key, (name, words) in VIEW_KEYS.items():
        i = values.get(key)
        if isinstance(i, int) and 0 <= i < len(words):
            out[name] = words[i]
    return out


def to_color(values):
    return {k: values.get(k, default) for k, default in COLOR.items()}


def named(choices):
    """The panel's OCIO choices for the Render item: "" stands for none."""
    return [{"value": "" if c == ocio.NONE else c, "label": c} for c in choices]


def from_settings(settings):
    """Every value for the kit's settings (pages and view)."""
    out = {}
    for page, defaults in pages.defaults().items():
        out.update(defaults)
        out.update({k: v for k, v in (settings.get(page) or {}).items() if k in defaults})
    view = settings.get(pages.VIEW) or {}
    for key, (name, words) in VIEW_KEYS.items():
        out[key] = words.index(view[name]) if view.get(name) in words else VIEW_DEFAULTS.get(key, 0)
    return out


def changes(now, wanted):
    """[(key, text for the command)] that make `now` the wanted values."""
    return [(k, _text(v)) for k, v in wanted.items() if k in now and not same(now[k], v)]


def _text(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    return repr(value) if isinstance(value, float) else str(value)


# ------------------------------------------------------------ kit.toml


def _fields(panel, page):
    known = set(pages.keys(page)) | (set(VIEW_KEYS) if page == "kernel" else set())
    return [f for f in panel["field"] if f["key"] in known]


TYPES = {"check": "bool", "count": "int", "choice": "int", "number": "float", "text": "string"}


def _kernels_with(key):
    """The kernel numbers whose kernel has the field, None: all of them."""
    has = [i for i, k in enumerate(pages.KERNEL_TYPES) if key not in pages.kernel_hidden(k)]
    return None if len(has) == len(pages.KERNEL_TYPES) else has


def _setting(field, page=None):
    kind = field["kind"]
    row = [("key", field["key"]), ("label", field["label"]), ("type", TYPES[kind])]
    default = field["default"]
    row.append(("default", float(default) if kind == "number" else default))
    if kind == "choice":
        row.append(("choices", [{"value": i, "label": c} for i, c in enumerate(field["choices"])]))
    if kind in ("count", "number"):
        row += [(k, field[k]) for k in ("min", "max") if k in field]
        if kind == "count":
            row += [(k, v) for k, v in (("min", 0), ("max", COUNT_MOST)) if k not in field]
    if "hint" in field:
        row.append(("hint", field["hint"]))
    if page:
        row += [("tab", TABS[page]), ("section", field["section"])]
    if page == "kernel" and field["key"] != KERNEL_TYPE:
        has = _kernels_with(field["key"])
        if has:
            row.append(("enabled_by", {"key": KERNEL_TYPE, "is": has}))
    return row


OWN = (
    {"key": PREVIEW_SIZE, "label": "Live Preview Size", "kind": "choice",
     "choices": [label for label, _ in viewtools.SCALES], "default": VIEW_DEFAULTS[PREVIEW_SIZE],
     "hint": "The size of the live picture. Render (F9) always has the full size"},
    {"key": APPLY_IMAGER, "label": "Apply Imager", "kind": "check", "default": True,
     "hint": "Render (F9) looks like the live picture, with the Imager's exposure and tone mapping. "
             "Off: the linear light as Octane renders it"},
)


# What a tab's Defaults button leaves alone
STAYS = {"kernel": ". The kernel and the clay mode stay", "imager": ". OCIO and the LUT stay"}
_COLOR_PLACE = [("tab", TABS["imager"]), ("section", "Colour")]
COLOR_ROWS = (
    [("key", OCIO_CONFIG), ("label", "OCIO Config"), ("type", "string"), ("default", ""),
     ("file", True), ("extensions", ["ocio"]),
     ("hint", "Octane takes it as its own preference, so its other projects use it too")],
    [("key", OCIO_VIEW), ("label", "OCIO View"), ("type", "string"), ("default", ""),
     ("choices", named(ocio.view_choices({}))), ("choices_change", True)],
    [("key", OCIO_LOOK), ("label", "OCIO Look"), ("type", "string"), ("default", ""),
     ("choices", named(ocio.look_choices({}))), ("choices_change", True)],
    [("key", LUT), ("label", "LUT File"), ("type", "string"), ("default", ""),
     ("file", True), ("extensions", ["cube", "csp", "3dl", "spi1d", "spi3d", "lut"])],
    [("key", LUT_STRENGTH), ("label", "LUT Strength"), ("type", "float"), ("default", 1.0),
     ("min", 0.0), ("max", 1.0), ("unit", "percent"), ("enabled_by", LUT)],
)


def _toml(value):
    from .materials import _toml_value
    if isinstance(value, dict):
        return "{ %s }" % ", ".join("%s = %s" % (k, _toml(v)) for k, v in value.items())
    if isinstance(value, list):
        return "[%s]" % ", ".join(_toml(v) for v in value)
    return _toml_value(value)


def manifest_tables(panels):
    """The `[[renderer]]` for kit.toml, from the manifest's panels ({id:
    panel})."""
    lines = ["# Octane as a renderer of the Render item, with its settings (made by",
             "# `python3 -m octane_bridge.renderer_settings` from the panels above; edit there).", "",
             "[[renderer]]", "name = %s" % _toml(NAME), 'label = "Octane"', 'command = "renderFrame"',
             'live_command = "drawLive"', 'snapshot = "none"', 'ignores = ["samples"]',
             'uses = ["transparent_background"]',
             "cancel_grace_seconds = 30", ""]
    rows = [_setting(f) for f in OWN]
    for page in pages.PAGES:
        rows += [_setting(f, page) for f in _fields(panels[page], page)]
        if page == "imager":
            rows += [row + _COLOR_PLACE for row in COLOR_ROWS]
    for row in rows:
        lines += ["[[renderer.setting]]"] + ["%s = %s" % (k, _toml(v)) for k, v in row] + [""]
    for page in pages.PAGES:
        lines += ["[[renderer.button]]", "label = %s" % _toml("%s Defaults" % TABS[page]),
                  "command = %s" % _toml("octane_bridge.settings page:%s action:reset" % page),
                  "tab = %s" % _toml(TABS[page]),
                  "hint = %s" % _toml("Puts this tab's values back to Octane's own" + STAYS.get(page, "")), ""]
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
