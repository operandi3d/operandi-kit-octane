# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""The compositor as a layer stack, like After Effects: the file
Operandi's stack view draws (`stack` in the kit's "compositor" view,
docs/KITS.md "Stack views") and the changes it sends back
(octane_bridge.compStack).

Comps are tabs. A row per layer, top first: eye, solo, name, mode,
opacity, track matte; its effects and masks fold open under it. Right of
the columns, each layer has its bar in the scene's time range (the frames
it is on) and the frames of its keys.
"""
import json
import os

import copy

from . import comp_image, comp_masks, comp_menu, comp_time, compositor

COLUMNS = [
    {"key": "on", "label": "", "kind": "check", "width": 22},
    {"key": "solo", "label": "S", "kind": "check", "width": 22},
    {"key": "name", "label": "Layer", "kind": "label", "width": 170},
    {"key": "mode", "label": "Mode", "kind": "choice", "width": 110},
    {"key": "opacity", "label": "Opacity", "kind": "number", "width": 66,
     "min": 0, "max": 100, "suffix": "%", "decimals": 0},
    {"key": "matte", "label": "Track Matte", "kind": "choice", "width": 140, "whip": True},
]
NO_MATTE = "None"


NO_PRECOMP = "A comp can't go into itself, nor into a comp it holds"

ICONS = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                     "icons")


def tools():
    """The icon bar under the layers (Leo, 2026-12-15: as in AE, the comp's
    and the layer's commands as icons under the layers). row: acts on the
    chosen row."""
    def tool(label, icon, action, row=False):
        return {"label": label, "icon": os.path.join(ICONS, icon), "action": action, "row": row}
    return [tool("New Comp", "comp_new.svg", "newcomp"),
            tool("Show Comp in Render View", "comp_show.svg", "showcomp"),
            tool("Graph Editor: the comp's keys", "graph.svg", "grapheditor"),
            tool("Duplicate Layer", "layer_duplicate.svg", "duplicate", row=True),
            tool("Delete the chosen layer, effect or mask", "delete.svg", "delete", row=True)]


def build(comps, index, selected, closed, time, key_frames=None, rendered=(), channel_frames=None,
          opened=(), hidden=()):
    """The stack file as a dict. index: the comp shown; selected: the id
    of the chosen row; closed: ids of folded layers; time: {start, end,
    now} in frames; key_frames: {row id: [frames]}; rendered: the names
    of the passes Octane renders now (ticked in the menus);
    channel_frames: {channel name: [frames]} (comp_time.channel_keys);
    opened: ids of effects and masks shown open (they start folded);
    hidden: folded layers whose values with keys are hidden too (U)."""
    global _view_extra
    _view_extra = (channel_frames or {}, set(opened), set(hidden))
    out = {"command": "octane_bridge.compStack", "columns": COLUMNS, "rows": [],
           "tabs": [{"id": c["id"], "label": c["name"], "menu": comp_menu.tab_menu(c)} for c in comps],
           "menu": comp_menu.stack_menu(rendered),
           # the render view's pass row lists the comps too: not droppable
           "no_drop": {},
           "tools": tools(),
           "empty": "No comps yet: right-click here, New Comp."}
    if time:
        out["time"] = time
    if not comps:
        return out
    c = comps[max(0, min(len(comps) - 1, index))]
    out["tab"] = c["id"]
    # another comp dragged in becomes a pre-comp; not one that would hold
    # this comp (itself, or one that has it inside)
    out["no_drop"] = {o["name"]: NO_PRECOMP for o in comps
                      if o["id"] == c["id"] or compositor.uses(comps, o, c["id"])}
    out["menu"] = comp_menu.stack_menu(rendered, [o for o in comps if o["name"] not in out["no_drop"]])
    layers = c["layers"]
    if not layers:
        out["empty"] = ("Comp %s has no layers: drag a pass here from the render view, "
                        "or right-click, Add Layer." % c["name"])
    mattes = comp_masks.mattes_of(layers)
    names = {l["id"]: compositor.layer_text(0, l, detail=False)[2:] for l in layers}
    for layer in reversed(layers):
        out["rows"].extend(_layer_rows(layer, layers, names, mattes, selected, closed, time,
                                       key_frames or {}, rendered))
    return out


_view_extra = ({}, set(), set())


def has_keys(layer):
    """Whether the layer or one of its effects or masks is animated."""
    return any(t.get("keys") for t in [layer] + list(layer.get("effects") or ())
               + list(layer.get("masks") or ()))


def property_rows(target, depth, layer_id=None):
    """A row per value of the target that can hold keys (After Effects'
    twirled-open values): its id is <target id>|<key>; an animated one
    stays shown while its parent is folded."""
    channel_frames = _view_extra[0]
    rows = []
    for f in comp_menu.property_fields(target):
        rows.append({"id": "%s|%s" % (target["id"], f["key"]), "depth": depth, "fixed": True,
                     "cells": {}, "field": f,
                     "pinned": bool(f.get("animated")) and (layer_id or target["id"]) not in _view_extra[2],
                     "keys": channel_frames.get(comp_time.channel(target["id"], f["key"]), [])})
    return rows


def _layer_rows(layer, layers, names, mattes, selected, closed, time, key_frames, rendered):
    source = layer["kind"] in compositor.SOURCES
    kids = list(layer.get("effects") or ()) + list(layer.get("masks") or ())
    cells = {"on": bool(layer.get("on", True)), "name": names[layer["id"]]}
    if source:
        cells["solo"] = bool(layer.get("solo"))
        cells["mode"] = {"value": layer.get("blend", "Normal"), "choices": compositor.blend_names()}
        cells["opacity"] = round(layer.get("opacity", 1.0) * 100.0, 1)
    if layer["kind"] != "cryptomatte":
        m = layer.get("matte")
        others = [names[l["id"]] for l in layers if l["id"] != layer["id"]]
        cells["matte"] = {"value": names.get(m["layer"], NO_MATTE) if m else NO_MATTE,
                          "choices": [NO_MATTE] + others}
    row = {"id": layer["id"], "depth": 0, "cells": cells, "selected": layer["id"] == selected,
           "dim": not layer.get("on", True) or layer["id"] in mattes,
           "keys": _keys_of(layer, key_frames, layer["id"] in closed),
           "menu": _menu_beside(comp_menu.layer_menu(layer, rendered), layer, cells)}
    notes = []
    if comp_masks.is_crypto(layer):
        notes.append(comp_masks.crypto_note(layer))
    if layer["id"] in mattes:
        notes.append("matte of " + ", ".join(names.get(i, i) for i in mattes[layer["id"]]))
    if notes:
        row["note"] = " · ".join(notes)
    props = property_rows(layer, 1)
    if kids or props:
        row["open"] = layer["id"] not in closed
    if time:
        start = layer.get("start", time["start"])
        end = layer.get("end", time["end"])
        row["bar"] = [start, end]
    rows = [row] + props
    for e in layer.get("effects") or ():
        cells = {"on": bool(e.get("on", True)), "name": "fx " + compositor.layer_text(0, e, detail=False)[2:]}
        rows.append({"id": e["id"], "depth": 1, "cells": cells, "fixed": True,
                     "selected": e["id"] == selected, "dim": not e.get("on", True),
                     "keys": key_frames.get(e["id"], []),
                     "menu": _menu_beside(comp_menu.effect_menu(e), e, cells)})
        _child_props(rows, e, layer["id"])
    for m in layer.get("masks") or ():
        cells = {"on": bool(m.get("on", True)), "name": "mask " + comp_masks.describe(m),
                 "mode": {"value": m["mode"].title(), "choices": [x.title() for x in comp_masks.MASK_MODES]},
                 "opacity": round(m.get("opacity", 1.0) * 100.0, 1)}
        rows.append({"id": m["id"], "depth": 1, "cells": cells, "fixed": True,
                     "selected": m["id"] == selected, "dim": not m.get("on", True),
                     "keys": key_frames.get(m["id"], []),
                     "menu": _menu_beside(comp_menu.mask_menu(m), m, cells)})
        _child_props(rows, m, layer["id"])
    return rows


def _menu_beside(menu, target, cells):
    """A row's right-click menu without the values its row already shows,
    in its cells or as its value rows (Leo, 2026-12-15: the same channels
    twice); leading and doubled separators go too."""
    shown = set(cells) | {f["key"] for f in comp_menu.property_fields(target)}
    out = []
    for e in menu:
        if "field" in e and e["field"].get("key") in shown:
            continue
        if e.get("separator") and (not out or out[-1].get("separator")):
            continue
        out.append(e)
    return out


def _child_props(rows, child, layer_id):
    """An effect's or mask's values under its row, folded until opened."""
    props = property_rows(child, 2, layer_id)
    if props:
        rows[-1]["open"] = child["id"] in _view_extra[1]
        rows.extend(props)


def _keys_of(layer, key_frames, folded):
    """A layer row's key frames: its own, and its effects' and masks'
    while they are folded away."""
    frames = set(key_frames.get(layer["id"], ()))
    if folded:
        for child in list(layer.get("effects") or ()) + list(layer.get("masks") or ()):
            frames.update(key_frames.get(child["id"], ()))
    return sorted(frames)


def find(comps, row_id):
    """(comp, layer, child or None) for a row id; None when it's gone."""
    for c in comps:
        for layer in c["layers"]:
            if layer["id"] == row_id:
                return c, layer, None
            for child in list(layer.get("effects") or ()) + list(layer.get("masks") or ()):
                if child["id"] == row_id:
                    return c, layer, child
    return None


def set_value(comps, row_id, key, value):
    """A cell changed in the stack. Returns the layer (for keys)."""
    found = find(comps, row_id)
    if found is None:
        raise ValueError("no row %s" % row_id)
    _, layer, child = found
    target = child if child is not None else layer
    if key in ("on", "solo", "invert"):
        target[key] = str(value).lower() in ("1", "true", "on", "yes")
    elif key == "amount" or key.startswith(comp_menu.PIN):
        comp_menu.set_pin_field(target, key, value)
    elif key in ("feather", "expand", "mattes") and child is not None:
        comp_masks.update_mask(child, **{key: value})
    elif key == "mattes" and comp_masks.is_crypto(layer):
        comp_masks.set_crypto_names(layer, comp_masks.parse_names(value))
    elif key == "type" and child is not None:
        comp_masks.update_mask(child, type=str(value).lower())
    elif key == "opacity":
        target["opacity"] = max(0.0, min(1.0, float(value) / 100.0))
    elif key in comp_image.PLACEMENT_KEYS and child is None:
        comp_time.put(layer, key, float(value))
    elif key == "follow" and child is None:
        lid = comp_menu.locator_id(value)
        if lid is None:
            layer.pop("follow", None)
        else:
            layer["follow"] = lid
    elif (key, target.get("kind")) in (("file", "lut"), ("ocio", "ociolook")):
        comp_menu.set_look_field(target, key, value)
    elif key == "file" and child is None and layer["kind"] == "image":
        compositor.update_layer(layer, file=value)
    elif key in comp_time.BOX_KEYS and child is not None:
        # percent in the stack, a part of the picture in the box
        comp_time.put(child, key, float(value) / 100.0)
    elif key == "mode" and child is None:
        compositor.update_layer(layer, blend=value)
    elif key == "mode":
        comp_masks.update_mask(child, mode=value)
    elif key == "mattemode" and child is None:
        if not layer.get("matte"):
            raise ValueError("the layer has no track matte")
        layer["matte"]["mode"] = comp_masks.matte_mode(value)
    elif key == "matte" and child is None:
        layers = found[0]["layers"]
        names = {compositor.layer_text(0, l, detail=False)[2:]: i for i, l in enumerate(layers)}
        i = layers.index(layer)
        mode = (layer.get("matte") or {}).get("mode", "alpha")
        comp_masks.set_matte(layers, i, None if value == NO_MATTE else names.get(value), mode)
    else:
        raise ValueError("%s can't be set here" % key)
    return target


def whip(comps, row_id, key, to):
    """A pick whip dragged from row_id's `key` cell onto row `to`, as in
    After Effects: the track matte becomes that layer (its mode stays)."""
    if key != "matte":
        raise ValueError("%s has no pick whip" % key)
    found, other = find(comps, row_id), find(comps, to)
    if found is None or other is None:
        raise ValueError("no row %s" % (to if found else row_id))
    if other[2] is not None:
        raise ValueError("Only a layer (not an effect or mask) can be a matte")
    if other[0] is not found[0]:
        raise ValueError("A track matte comes from the same comp")
    layers = found[0]["layers"]
    mode = (found[1].get("matte") or {}).get("mode", "alpha")
    comp_masks.set_matte(layers, layers.index(found[1]), layers.index(other[1]), mode)


def new_matte(comps, row_id):
    """A Cryptomatte layer above the layer, as its track matte (alpha),
    as qkLiveBridge's "New Cryptomatte Matte"; returns it."""
    found = find(comps, row_id)
    if found is None or found[2] is not None:
        raise ValueError("choose a layer for the matte")
    c, layer, _ = found
    at = compositor.new_layer(c, "cryptomatte")
    matte = c["layers"][at]
    place_layer(comps, comps.index(c), at, layer["id"], "above")
    layers = c["layers"]
    comp_masks.set_matte(layers, layers.index(layer), layers.index(matte), "alpha")
    return matte


def duplicate(comps, row_id):
    """A copy of a layer above it (new ids, its own keys dropped: they are
    channels of the original); returns the copy."""
    found = find(comps, row_id)
    if found is None or found[2] is not None:
        raise ValueError("only a layer can be duplicated")
    c, layer, _ = found
    twin = copy.deepcopy(layer)
    new_id = "%sl%d" % (c["id"], c.get("next", 1))
    c["next"] = c.get("next", 1) + 1
    old = layer["id"]
    for t in [twin] + list(twin.get("effects") or ()) + list(twin.get("masks") or ()):
        t["id"] = new_id + t["id"][len(old):]
        t.pop("keys", None)
    twin.pop("matte", None)
    c["layers"].insert(c["layers"].index(layer) + 1, twin)
    return twin


def delete(comps, row_id):
    """Removes a layer, effect or mask; returns what went (for its keys)."""
    found = find(comps, row_id)
    if found is None:
        raise ValueError("no row %s" % row_id)
    c, layer, child = found
    if child is None:
        c["layers"].remove(layer)
        for other in c["layers"]:
            if (other.get("matte") or {}).get("layer") == layer["id"]:
                other.pop("matte")
        return layer
    for key in ("effects", "masks"):
        if child in (layer.get(key) or ()):
            layer[key].remove(child)
            if not layer[key]:
                layer.pop(key)
    return child


def place_layer(comps, comp_index, layer_index, target_id, place):
    """Moves a new layer (at layer_index) next to a row: above or below
    the target layer; on top without one."""
    c = comps[comp_index]
    layer = c["layers"][layer_index]
    if target_id:
        moved = move(comps, layer["id"], target_id, place or "above")
        if moved:
            return
    c["layers"].remove(layer)
    c["layers"].append(layer)


def move(comps, row_id, to, place):
    """A layer dragged onto another layer's row: above or below it in the
    stack (top first, so above = a higher index)."""
    a, b = find(comps, row_id), find(comps, to)
    if a is None or b is None or a[2] is not None or a[0] is not b[0]:
        return False
    layers = a[0]["layers"]
    layers.remove(a[1])
    i = layers.index(b[1]) + (1 if place == "above" else 0)
    layers.insert(i, a[1])
    return True


def solo_applied(comps):
    """Comps as Octane gets them: with a solo layer in a comp, the layers
    that blend and aren't solo are off."""
    out = []
    for c in comps:
        solo = any(l.get("solo") for l in c["layers"] if l["kind"] in compositor.SOURCES)
        if not solo:
            out.append(c)
            continue
        c = dict(c, layers=[dict(l) for l in c["layers"]])
        for l in c["layers"]:
            if l["kind"] in compositor.SOURCES and not l.get("solo"):
                l["on"] = False
        out.append(c)
    return out


def write(folder, stack):
    """ui/comp_stack.json, only when it changed; True when written."""
    path = os.path.join(folder, "comp_stack.json")
    text = json.dumps(stack, sort_keys=True)
    try:
        with open(path) as f:
            if f.read() == text:
                return False
    except OSError:
        pass
    os.makedirs(folder, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        f.write(text)
    os.replace(tmp, path)
    return True


def time_of(info):
    """The scene's range and current frame from the snapshot's time."""
    fps = float(info.get("fps") or 24.0)
    start = int(round(float(info.get("start", 0.0)) * fps))
    end = int(round(float(info.get("end", 0.0)) * fps))
    now = int(round(float(info.get("current") or 0.0) * fps))
    return {"start": start, "end": max(end, start + 1), "now": now}
