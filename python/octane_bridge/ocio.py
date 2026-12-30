# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""The views and looks of an OCIO config, for the panel's drop-downs.

Reads the config's YAML just far enough for its names: under `displays:`
each display and its views (`- !<View> {name: ...}`), under `looks:` each
look's `name:`, and `active_displays` / `active_views` when the config
narrows the list. No YAML library is needed (Operandi's Python may lack
one)."""
import re

NONE = "(none)"
VIEW_LOOK = "(view look)"

_NAME = re.compile(r"""name:\s*("([^"]*)"|'([^']*)'|[^,}\n]+)""")


def _name(text):
    m = _NAME.search(text)
    if not m:
        return None
    return (m.group(2) or m.group(3) or m.group(1)).strip()


def _list(value):
    value = value.strip()
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
    return [v.strip().strip("\"'") for v in value.split(",") if v.strip()]


def parse(text):
    """{"views": ["Display: View", ...], "looks": [...]} of a config."""
    displays, looks = [], []
    active_displays = active_views = None
    section, display, indent = None, None, None
    pending_look = False
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].rstrip() if "#" in raw and "!<" not in raw else raw.rstrip()
        if not line.strip():
            continue
        depth = len(line) - len(line.lstrip())
        stripped = line.strip()
        if depth == 0:
            key = stripped.split(":", 1)[0]
            rest = stripped.split(":", 1)[1] if ":" in stripped else ""
            section = key
            display = None
            if key == "active_displays":
                active_displays = _list(rest)
            elif key == "active_views":
                active_views = _list(rest)
            continue
        if section == "displays":
            if not stripped.startswith("-") and stripped.endswith(":"):
                if indent is None or depth <= indent:
                    indent = depth
                    display = stripped[:-1].strip().strip("\"'")
                    displays.append((display, []))
                continue
            if display is not None and "!<View>" in stripped:
                name = _name(stripped)
                if name:
                    displays[-1][1].append(name)
        elif section == "looks":
            if "!<Look>" in stripped:
                name = _name(stripped)
                if name:
                    looks.append(name)
                else:
                    pending_look = True
            elif pending_look and stripped.startswith("name:"):
                looks.append(_name(stripped))
                pending_look = False
    views = []
    for d, vs in displays:
        if active_displays and d not in active_displays:
            continue
        for v in vs:
            if active_views and v not in active_views:
                continue
            views.append("%s: %s" % (d, v))
    return {"views": views, "looks": looks}


def read(path):
    """parse() of the file at path; empty lists when it can't be read."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return parse(f.read())
    except OSError:
        return {"views": [], "looks": []}


def view_choices(info):
    return [NONE] + list(info.get("views") or [])


def look_choices(info):
    return [NONE, VIEW_LOOK] + list(info.get("looks") or [])
