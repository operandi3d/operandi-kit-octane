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

Operandi's own Light Linking (a light's Include or Exclude group, `links` in
the snapshot) reaches Octane the same way: assign() gives the lights of one
group a light pass ID that no other light has, and mask_of() takes that
ID's bit from the objects they don't light. In Operandi such an object
doesn't stop the light either: its shadow is gone. Octane does that with
trace sets: every list of items is a set of its own (sets_of(), the object
layer's traceSets), and the light's shadow rays leave that set out, or with
Include all but that set (shadow_set()).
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


def _rule(light):
    """A light's own linking (mode, item ids), or None: it lights everything."""
    links = light.get("links") or {}
    items = tuple(sorted({int(i) for i in links.get("items") or ()}))
    if links.get("mode") == "include":
        return ("include", items)
    return ("exclude", items) if links.get("mode") == "exclude" and items else None


def _trace_set(items, names):
    """The set's name of a list of items, from `names`, which it adds to."""
    if items not in names:
        names[items] = next(n for n in ("link%d" % i for i in range(1, len(names) + 2)) if n not in names.values())
    return names[items]


def shadow_set(rule):
    """What the shadow rays of a rule's lights pass through, as Octane's
    trace set text: the set, or with a hyphen all but it."""
    return ("-" if rule[1] == "include" else "") + rule[4]


def sets_of(item, rules):
    """The trace sets item `item` is in, as the object layer's text."""
    return ",".join(sorted({r[4] for r in rules or () if item in r[2]}))


def assign(entries, lights, sun=None, before=None):
    """Gives linked lights a light pass ID of their own, in their `lights`
    entries. Lights with the same links share one. An ID set on a light
    stays where no other light with other links has it. sun: the id of the
    light that is the daylight's sun. before: the rules of the last call, so
    a light keeps its ID from one call to the next.
    A linked entry also gets `shadowSet`, what its shadow rays leave out.
    Returns (rules, note): rules [(bit, mode, item ids, the ID it had, trace
    set)] for mask_of() and sets_of(), note what didn't fit."""
    by_id = {str(light.get("id")): light for light in lights or []}
    groups, of_pass = {}, {}
    for e in entries:
        if e.get("kind") == "PORTAL":
            continue
        rule = _rule(by_id.get(e["id"]) or {})
        had = int((e.get("emission") or {}).get("lightPassId") or 1)
        of_pass.setdefault(had, set()).add(rule)
        if rule:
            groups.setdefault((rule, had), []).append(e)
    rules, without, moved = [], 0, False
    # the trace set of each list of items; a list keeps its set. Octane takes
    # 31 in a scene (measured), the pass IDs run out before
    names = {r[2]: r[4] for r in before or ()}
    rule = _rule(by_id.get(str(sun)) or {}) if sun is not None else None
    if rule:
        rules.append((0,) + rule + (None, _trace_set(rule[1], names)))
    kept = {(r[1:3], r[3]): r[0] - 1 for r in before or () if r[0] > 1}
    free = [n for n in range(PASS_COUNT, 1, -1) if n not in of_pass]
    # those that had an ID first, so that a new light doesn't take it
    for (rule, had), of_group in sorted(groups.items(), key=lambda g: (g[0] not in kept, g[0])):
        own = had > 1       # 1 is every light's
        if own and of_pass[had] == {rule}:
            number = had
        elif free:
            number = kept.get((rule, had))
            if number not in free:
                number = free[0]
            free.remove(number)
            moved = moved or own
        else:
            without += len(of_group)
            continue
        for e in of_group:
            e.setdefault("emission", {})["lightPassId"] = number
        rules.append((number + 1,) + rule + (had, _trace_set(rule[1], names)))
        for e in of_group:
            e["shadowSet"] = shadow_set(rules[-1])
    note = []
    if without:
        note.append("%d linked light%s everything: Octane has %d light pass IDs"
                    % (without, " lights" if without == 1 else "s light", PASS_COUNT))
    if moved:
        note.append("linked lights that share a Light Pass ID with others got IDs of their own")
    return rules, "; ".join(note)


def mask_of(item, rules, mask=None):
    """The light pass mask of item `item` under the lights' `rules`, and
    `mask` from the panel; None when every light lights it."""
    out = ALL if mask is None else mask
    for bit, mode, items, had, _name in rules or ():
        # the panel's switch of the ID the light had counts for its new one
        off = had is not None and mask is not None and not mask & (1 << (had + 1))
        if off or (item in items) != (mode == "include"):
            out &= ~(1 << bit)
        elif had is not None and mask is not None:
            out |= 1 << bit
    return None if out == ALL else out
