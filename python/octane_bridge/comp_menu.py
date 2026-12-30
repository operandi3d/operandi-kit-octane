# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""The right-click menus of the Compositor view (comp_stack.py): a row's
settings, every number and switch with a stopwatch that keys it, and its
commands (add an effect or a mask, change the pass, duplicate, delete);
and the stack's own menu (add a layer: any render pass, a light mixer, a
solid, an adjustment).

A field's key is what compStack action:set and action:animate get back:
on, opacity, mode, amount (the pin an adjustment's amount goes to),
pin_<name> (any other Octane pin of comp_schema.py), and a mask's invert,
feather, expand and type.
"""
import re

from . import comp_masks, comp_schema, comp_time, compositor

PIN = comp_time.PIN


def _field(key, label, kind, value, target, **more):
    f = {"key": key, "label": label, "kind": kind, "value": value}
    # a stopwatch on numbers and the on switch (comp_time.channel_spec)
    if kind == "number" or key == "on":
        f["animated"] = key in (target.get("keys") or ())
    f.update({k: v for k, v in more.items() if v is not None})
    return {"field": f}


def _number(key, label, value, target, lo=None, hi=None, suffix=None, decimals=3):
    return _field(key, label, "number", value, target, min=lo, max=hi, suffix=suffix, decimals=decimals)


def pin_fields(target):
    """The fields of the target's Octane pins (comp_schema.PINS), grouped
    pins in submenus."""
    kind = compositor._kind(target["kind"])
    out, groups = [], {}
    pins = target.get("pins") or {}
    for name, label, typ, default, lo, hi, choices, group in comp_schema.pins(kind[2]):
        key = "amount" if name == kind[3] else PIN + name
        value = target.get("amount", default) if key == "amount" else pins.get(name, default)
        if typ == "bool":
            entry = _field(key, label, "check", bool(value), target)
        elif typ == "enum":
            names = [c[0] for c in choices]
            shown = next((c[0] for c in choices if c[1] == value), names[0])
            entry = _field(key, label, "choice", shown, target, choices=names)
        else:
            entry = _number(key, label, value, target, lo, hi,
                            decimals=0 if typ == "int" else 4)
        if group:
            if group not in groups:
                groups[group] = {"label": group, "items": []}
                out.append(groups[group])
            groups[group]["items"].append(entry)
        else:
            out.append(entry)
    return out + look_fields(target)


# The looks of the OCIO config in use; set before the stack file is written.
LOOKS = []


def look_fields(target):
    """A LUT's file and an OCIO look's name: no pins of Octane's."""
    if target["kind"] == "lut":
        return [_field("file", "File", "label", target.get("file", ""), target),
                {"label": "Choose LUT File…", "action": "lutpanel"}]
    if target["kind"] == "ociolook":
        now = target.get("ocio", "")
        if not LOOKS:
            return [_field("ocio", "Look", "label", now, target)]
        names = [NO_FOLLOW] + LOOKS + ([now] if now and now not in LOOKS else [])
        return [_field("ocio", "Look", "choice", now or NO_FOLLOW, target, choices=names)]
    return []


def set_look_field(target, key, value):
    text = str(value or "").strip()
    text = "" if text == NO_FOLLOW else text
    if key == "file":
        import os
        text = os.path.expanduser(text)
        if text and not os.path.isfile(text):
            raise ValueError("No LUT file %s" % text)
    target[key] = text


def set_pin_field(target, key, value):
    """A pin field changed: the value as the pin takes it."""
    kind = compositor._kind(target["kind"])
    name = kind[3] if key == "amount" else key[len(PIN):]
    p = comp_schema.pin(kind[2], name)
    if p is None and key != "amount":
        raise ValueError("%s has no setting %s" % (kind[1], name))
    typ = p[2] if p else "float"
    if typ == "enum":
        table = dict(p[6])
        v = table.get(str(value))
        if v is None:
            v = int(float(value))
    elif typ == "bool":
        v = str(value).lower() in ("1", "true", "on", "yes")
    elif typ == "int":
        v = int(round(float(value)))
    else:
        v = float(value)
    if key == "amount":
        target["amount"] = float(v)
    else:
        target.setdefault("pins", {})[name] = v


def _effect_menu():
    items = []
    for cat in compositor.CATEGORIES:
        kinds = [k for k in compositor.KINDS if k[4] == cat and k[0] not in compositor.SOURCES]
        if kinds:
            items.append({"label": cat, "items": [{"label": k[1], "action": "effect", "value": k[0]}
                                                  for k in kinds]})
    return {"label": "Add Effect", "items": items}


def pass_menu(action, label, rendered, current=None):
    """All of Octane's AOVs by group; ticked: rendered now (or the
    current pass with `current`)."""
    rendered = {str(r).lower() for r in rendered}
    groups, top = {}, []
    for group, name, _ in comp_schema.AOVS:
        on = name.lower() == str(current).lower() if current else name.lower() in rendered
        entry = {"label": name, "action": action, "value": "pass:" + name if action == "add" else name,
                 "checked": on}
        if not group:
            top.append(entry)
            continue
        groups.setdefault(group, {"label": group, "items": []})["items"].append(entry)
    return {"label": label, "items": top + list(groups.values())}


def layer_menu(layer, rendered):
    source = layer["kind"] in compositor.SOURCES
    out = [_field("on", "Visible", "check", bool(layer.get("on", True)), layer)]
    if source:
        out.append(_number("opacity", "Opacity", round(layer.get("opacity", 1.0) * 100.0, 1), layer,
                           0, 100, "%", 0))
        out.append(_field("mode", "Mode", "choice", layer.get("blend", "Normal"), layer,
                          choices=compositor.blend_names()))
    out += pin_fields(layer)
    if layer["kind"] == "image":
        out += image_fields(layer)
    if comp_masks.is_crypto(layer):
        out += _crypto_fields(layer)
    if layer.get("matte"):
        out.append(_field("mattemode", "Track Matte", "choice", layer["matte"]["mode"].title(), layer,
                          choices=[m.title() for m in comp_masks.MATTE_MODES]))
    out.append({"separator": True})
    if layer["kind"] == "pass":
        out.append(pass_menu("pass", "Change Pass", rendered, layer.get("pass")))
    if source:
        out.append(_effect_menu())
        out += _clip_menu(bool(layer.get("effects")))
    # an adjustment layer takes masks and a track matte too, as in AE
    out.append({"label": "Add Mask", "items": [{"label": comp_masks.MASK_LABELS[s], "action": "mask",
                                                 "value": s} for s in comp_masks.MASK_SOURCES]})
    if not comp_masks.is_crypto(layer):
        out.append({"label": "New Cryptomatte Matte", "action": "newmatte"})
    out += [{"separator": True}, {"label": "Duplicate", "action": "duplicate"},
            {"label": "Delete", "action": "delete"}]
    return out


# The scene's locators (id, name), from the last snapshot: what a layer can
# follow (comp_image.follow). Set before the stack file is written.
LOCATORS = []
NO_FOLLOW = "None"


def locator_id(name):
    """A locator's id by its name in the Follow Item list; None for None."""
    if name in (None, "", NO_FOLLOW):
        return None
    return next((i for i, n in LOCATORS if n == name or i == str(name)), None)


def image_fields(layer):
    """An image layer's file and placement (comp_image), the placement
    with stopwatches."""
    from . import comp_image
    p = comp_image.placement(layer)
    return [_field("file", "File", "label", layer.get("file", ""), layer),
            _number("posX", "Position X", round(p["posX"], 2), layer, None, None, "%", 1),
            _number("posY", "Position Y", round(p["posY"], 2), layer, None, None, "%", 1),
            _number("scale", "Scale", round(p["scale"], 2), layer, 0, None, "%", 1),
            _number("rotation", "Rotation", round(p["rotation"], 2), layer, None, None, "°", 1),
            _field("follow", "Follow Item", "choice",
                   dict(LOCATORS).get(str(layer.get("follow")), NO_FOLLOW), layer,
                   choices=[NO_FOLLOW] + [n for _, n in LOCATORS])]


def effect_menu(effect):
    return ([_field("on", "On", "check", bool(effect.get("on", True)), effect)] + pin_fields(effect)
            + [{"separator": True}, {"label": "Copy Effect", "action": "copyfx"},
               {"label": "Remove Effect", "action": "delete"}])


def _clip_menu(has_effects):
    from . import comp_looks
    out = [{"label": "Copy Effects", "action": "copyfx"}] if has_effects else []
    return out + ([{"label": "Paste Effects", "action": "pastefx"}] if comp_looks.CLIP else [])


def looks_menu():
    """The kept looks, each to use on the comp shown or as a new one."""
    from . import comp_looks
    return {"label": "Looks", "items": [{"label": "Keep This Comp as a Look", "action": "keeplook"}] + [
        {"label": n, "items": [{"label": "Use on This Comp", "action": "uselook", "value": n},
                               {"label": "Open as New Comp", "action": "looktocomp", "value": n},
                               {"separator": True},
                               {"label": "Delete Look", "action": "deletelook", "value": n}]}
        for n in comp_looks.names()]}


def mask_menu(mask):
    out = [_field("on", "On", "check", bool(mask.get("on", True)), mask),
           _field("mode", "Mode", "choice", mask["mode"].title(), mask,
                  choices=[m.title() for m in comp_masks.MASK_MODES]),
           _field("invert", "Inverted", "check", bool(mask.get("invert")), mask),
           _number("opacity", "Opacity", round(mask.get("opacity", 1.0) * 100.0, 1), mask, 0, 100, "%", 0),
           _number("feather", "Feather", mask.get("feather", 0.0), mask, 0, 500, " px", 1),
           _number("expand", "Expand", mask.get("expand", 0.0), mask, -500, 500, " px", 1)]
    if mask["src"] in ("rect", "ellipse"):
        box = mask.get("box") or [0.0, 0.0, 1.0, 1.0]
        for i, (key, label) in enumerate(zip(comp_time.BOX_KEYS, ("Left", "Top", "Right", "Bottom"))):
            out.append(_number(key, label, round(float(box[i]) * 100.0, 2), mask, 0, 100, "%", 1))
    if mask["src"] == "crypto":
        out.append(_field("type", "Cryptomatte", "choice", mask.get("type", "material").title(), mask,
                          choices=[t.title() for t in sorted(comp_masks.CRYPTO_TYPES)]))
        out += _crypto_fields(mask)
    return out + [{"separator": True}, {"label": "Delete Mask", "action": "delete"}]


def _crypto_fields(target):
    """The picked names (editable, comma separated) and Clear."""
    return [_field("mattes", "Mattes", "label", ", ".join(comp_masks.crypto_names(target)), target),
            {"label": "Clear Mattes", "action": "clearmattes"},
            {"label": "Show Cryptomatte Pass", "action": "cryptopass"},
            {"label": "Show Comp Again", "action": "showcomp"}]


def tab_menu(comp):
    """A comp tab's right-click menu (Leo, 2026-12-11)."""
    return [{"field": {"key": "name", "label": "Name", "kind": "label", "value": comp["name"]}},
            {"label": "Show in Render View", "action": "showcomp"},
            {"label": "Keep as a Look", "action": "keeplook"},
            {"label": "Before / After", "action": "before"},
            {"separator": True},
            {"label": "New Comp", "action": "newcomp"},
            {"label": "Delete Comp", "action": "deletecomp"}]


def stack_menu(rendered, precomps=()):
    """The stack's own menu (right-click on its empty space)."""
    adjust = []
    for cat in compositor.CATEGORIES:
        kinds = [k for k in compositor.KINDS if k[4] == cat and k[0] not in compositor.SOURCES]
        if kinds:
            adjust.append({"label": cat, "items": [{"label": k[1], "action": "add", "value": "kind:" + k[0]}
                                                   for k in kinds]})
    layers = [pass_menu("add", "Render Pass", rendered)]
    layers += [{"label": k[1], "action": "add", "value": "kind:" + k[0]}
               for k in compositor.KINDS if k[0] in compositor.SOURCES and k[0] not in ("pass", "image", "comp")]
    layers.append({"label": "Image…", "action": "imagepanel"})
    if precomps:
        layers.append({"label": "Pre-comp", "items": [{"label": c["name"], "action": "add",
                                                       "value": "comp:" + c["id"]} for c in precomps]})
    return [{"label": "Add Layer", "items": layers},
            {"label": "Add Adjustment Layer", "items": adjust},
            looks_menu(),
            {"label": "Before / After", "action": "before"},
            {"separator": True},
            {"label": "New Comp", "action": "newcomp"},
            {"label": "Delete Comp", "action": "deletecomp"}]


def property_fields(target):
    """The values of a layer, effect or mask that can hold keys, as fields
    for the stack's property rows (After Effects' twirled-open values):
    the on switch, opacity and every number."""
    if "src" in target:
        entries = mask_menu(target)
    elif re.search(r"e\d+$", target["id"]):
        entries = effect_menu(target)
    else:
        entries = layer_menu(target, ())
    return [f for f in _flat_fields(entries) if "animated" in f and f["key"] != "on"]


def _flat_fields(entries):
    for e in entries:
        if "field" in e:
            yield e["field"]
        for f in _flat_fields(e.get("items") or ()):
            yield f
