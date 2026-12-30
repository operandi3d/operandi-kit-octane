# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""ORBX proxies: a mesh that Octane renders as an ORBX file, and the values
of the ORBX that Operandi can change.

The author of an ORBX leaves inputs open: Material In, Texture In, Float
In, Int In and Bool In nodes (Octane's input linkers), at the top of the
file or on the node graph that holds the model. Read Inputs asks Octane for
them and gives the mesh a user channel for each, so they can be edited,
keyed and wired like any channel:

  Texture In    a colour (RGB), or a number when the file has a grey value
  Float, Int    a number
  Bool In       on or off
  Material In   the name of an Operandi material; empty: the file's own
  Medium In, Emission In
                the name of the Operandi material that has it
  Transform In  position, rotation and scale, on top of the file's own
  Projection In a kind of projection and its size
  Geometry In   the name of an Operandi mesh

A Texture In has a second channel, "<name> from": the name of an Operandi
material whose colour it takes, with an image or a shader if it has one
("Paint:roughness" for another of its values), or the path of an image.
An input named like one of the mesh's own materials starts linked to it.
Names go from the whole to the part (body, body_trim): "body"
also finds the material "body_white", unless another input's name fits
that one better. "=body" there, or in a Material In, follows the input
of that name.

A channel left at the value it started with sends nothing: Octane keeps
what the file has, also where that is an image. The mesh remembers its file
and which channel belongs to which input in a tag (`octaneProxy`, JSON).
"""
import json
import os
import re

TAG = "octaneProxy"
PREFIX = "orbx_"
COMPONENTS = (".R", ".G", ".B")
# where a colour starts when the file has something else than a plain colour
UNKNOWN_COLOR = [0.5, 0.5, 0.5]
MOVING = ("animated", "key", "edited", "driven")
# the first service that knows the inputs
SERVICE = "0.8.59"

# what Operandi's materials have, by the words an input's name may end in
SLOTS = {"": "color", "color": "color", "colour": "color", "farbe": "color", "albedo": "color",
         "diffuse": "color", "roughness": "roughness", "rauheit": "roughness", "metallic": "metallic",
         "metalness": "metallic", "specular": "specular", "opacity": "opacity", "bump": "bump",
         "normal": "normal", "transmission": "transmission", "emission": "emission", "medium": "medium"}
PROJECTIONS = ["From File", "Mesh UV", "Box", "Spherical", "Cylindrical", "XYZ to UVW", "Triplanar"]
AXES = (".X", ".Y", ".Z")
PARTS = (("_pos", "Position", "distance", 0.0), ("_rot", "Rotation", "angle", 0.0), ("_scl", "Scale", "float", 1.0))
FROM = "_from"
# the ones that hold a name
NAMED = ("material", "medium", "emission", "geometry")
IMAGES = (".png", ".jpg", ".jpeg", ".exr", ".hdr", ".tif", ".tiff", ".tga", ".bmp", ".psd", ".tx", ".webp")


def decode(text):
    """The tag's text (or what Operandi's item list made of it) as a dict."""
    try:
        doc = text if isinstance(text, dict) else json.loads(text or "")
    except ValueError:
        return None
    if not isinstance(doc, dict) or not isinstance(doc.get("file"), str) or not doc["file"]:
        return None
    inputs = [i for i in doc.get("inputs") or [] if isinstance(i, dict)
              and i.get("name") and i.get("kind") and i.get("channel")]
    out = {"file": doc["file"], "inputs": inputs}
    follow = doc.get("follow")
    if isinstance(follow, dict) and follow:
        out["follow"] = {str(k): str(v) for k, v in follow.items()}
    return out


def encode(doc):
    return json.dumps(doc, sort_keys=True) if doc else ""


def channel_name(name, taken=()):
    """The user channel for input `name`: no spaces, colons, commas, dots."""
    base = PREFIX + (re.sub(r"[^\w]+", "_", str(name)).strip("_") or "input")
    out, i = base, 2
    while out in taken:
        out = "%s_%d" % (base, i)
        i += 1
    return out


def from_report(inputs, old=()):
    """(inputs for the tag, names Operandi can't set) from Octane's report
    ([{name, kind, default}]). An input that was there before with the same
    kind of channel keeps its channel, so its value, keys and wires stay."""
    before = {i["name"]: i for i in old}
    # Octane's plain JSON can turn an empty list into an object
    inputs = inputs if isinstance(inputs, list) else []
    out, skipped, taken = [], [], {i["channel"] for i in old}
    for r in inputs:
        name, kind, default = r.get("name"), r.get("kind"), r.get("default")
        if kind == "material":
            entry = {"kind": "material", "start": ""}
        elif kind == "texture":
            if isinstance(default, (int, float)) and not isinstance(default, bool):
                entry = {"kind": "float", "start": float(default)}
            elif isinstance(default, list) and len(default) >= 3:
                entry = {"kind": "color", "start": [float(v) for v in default[:3]]}
            else:
                entry = {"kind": "color", "start": list(UNKNOWN_COLOR)}
        elif kind in ("medium", "emission", "geometry"):
            entry = {"kind": kind, "start": ""}
        elif kind == "transform":
            entry = {"kind": "transform", "start": [p[3] for p in PARTS for _a in AXES]}
        elif kind == "projection":
            entry = {"kind": "projection", "start": [0, 1.0]}
        elif kind == "float":
            entry = {"kind": "float", "start": float(default or 0.0)}
        elif kind == "int":
            entry = {"kind": "int", "start": int(default or 0)}
        elif kind == "bool":
            entry = {"kind": "bool", "start": bool(default)}
        else:
            skipped.append(name)
            continue
        entry["name"] = name
        kept = before.get(name)
        if kept and kept["kind"] == entry["kind"]:
            entry["channel"] = kept["channel"]
        else:
            entry["channel"] = channel_name(name, taken)
            taken.add(entry["channel"])
        if kind == "texture":
            entry["from"] = entry["channel"] + FROM
        out.append(entry)
    return out, skipped


def add_lines(entry):
    """The commands (name, arguments) that make an input's user channel."""
    kind, start = entry["kind"], entry["start"]
    args = {"name": entry["channel"], "display": entry["name"]}
    add = "operandi.rig.userChannelAdd"
    more = ([(add, {"name": entry["from"], "display": entry["name"] + " from", "type": "string"})]
            if entry.get("from") else [])
    if kind in NAMED:
        return [(add, dict(args, type="string"))]
    if kind == "transform":
        return [(add, {"name": entry["channel"] + end, "display": "%s %s" % (entry["name"], label),
                       "type": ty, "mode": "xyz", "default": default}) for end, label, ty, default in PARTS]
    if kind == "projection":
        return [(add, dict(args, type="choice", choices=",".join(PROJECTIONS), default=0.0)),
                (add, {"name": entry["channel"] + "_size", "display": entry["name"] + " Size",
                       "type": "distance", "default": 1.0})]
    if kind == "color":
        out = [("operandi.rig.userChannelAdd", dict(args, type="float", mode="rgb", default=start[0]))]
        for part, value in zip(COMPONENTS[1:], start[1:]):
            if value != start[0]:
                out.append(("operandi.rig.userChannelSet", {"name": entry["channel"] + part, "value": value}))
        return out + more
    types = {"float": "float", "int": "integer", "bool": "boolean"}
    return [("operandi.rig.userChannelAdd", dict(args, type=types[kind], default=float(start)))] + more


def bases(entry):
    """The user channels of an input, without the .R, .X parts."""
    if entry["kind"] == "transform":
        return [entry["channel"] + p[0] for p in PARTS]
    if entry["kind"] == "projection":
        return [entry["channel"], entry["channel"] + "_size"]
    return [entry["channel"]] + ([entry["from"]] if entry.get("from") else [])


def link_line(entry, source):
    """The command that lets a Texture In take `source`: a material's name,
    "name:roughness" or an image's path; "" for its own value again."""
    return [("operandi.rig.userChannelSet", {"name": entry["from"], "text": str(source)})]


def is_image(text):
    return str(text).lower().endswith(IMAGES)


def _numbers(value):
    parts = value.replace(",", " ").split() if isinstance(value, str) else list(value)
    return [float(p) for p in parts]


def set_lines(entry, value):
    """The commands that give an input `value` (text, a number, a list; None:
    the file's own). Raises ValueError when it doesn't fit."""
    kind = entry["kind"]
    put = "operandi.rig.userChannelSet"
    clear = []
    if value is None:
        value = entry["start"]
        clear = link_line(entry, "") if entry.get("from") else []
    elif entry.get("from"):
        if isinstance(value, str):
            try:
                _numbers(value)
            except ValueError:
                if value.strip().lower() not in ("true", "on", "yes", "false", "off", "no"):
                    return link_line(entry, value)
        clear = link_line(entry, "")
    if kind in NAMED:
        return [(put, {"name": entry["channel"], "text": str(value)})]
    if kind == "color":
        parts = _numbers(value)
        if len(parts) == 1:
            parts = parts * 3
        if len(parts) != 3:
            raise ValueError("a colour is three numbers: 0.8,0.1,0.1")
        return [(put, {"name": entry["channel"] + c, "value": p}) for c, p in zip(COMPONENTS, parts)] + clear
    if kind == "transform":
        parts = _numbers(value)
        if len(parts) not in (3, 6, 9):
            raise ValueError("position, then rotation (radians), then scale: 3, 6 or 9 numbers")
        return [(put, {"name": c, "value": p}) for c, p in zip(channels(entry), parts)]
    if kind == "projection":
        if isinstance(value, str) and value in PROJECTIONS:
            value = [PROJECTIONS.index(value)]
        parts = _numbers(value if isinstance(value, (str, list, tuple)) else [value])
        return [(put, {"name": c, "value": p}) for c, p in zip(channels(entry), parts)]
    if isinstance(value, str) and value.strip().lower() in ("true", "on", "yes", "false", "off", "no"):
        value = value.strip().lower() in ("true", "on", "yes")
    return [(put, {"name": entry["channel"], "value": float(value)})] + clear


def channels(entry):
    """The channels that hold an input's value (without "<name> from")."""
    if entry["kind"] == "transform":
        return [entry["channel"] + p[0] + a for p in PARTS for a in AXES]
    if entry["kind"] == "projection":
        return bases(entry)
    if entry["kind"] == "color":
        return [entry["channel"] + c for c in COMPONENTS]
    return [entry["channel"]]


def _same(a, b):
    return abs(float(a) - float(b)) < 1e-6


def new_start(was, now, states):
    """[(channel, value)] that bring an input's channels from the value the
    file had (`was`) to the one it has now, [] when that is the same or
    somebody changed them. states: {channel: its operandi.channel.state}."""
    if was["kind"] in NAMED:
        return []
    old, new = (e["start"] if isinstance(e["start"], list) else [e["start"]] for e in (was, now))
    held = [states.get(c) or {} for c in channels(now)]
    if (len(old) != len(new) or all(_same(a, b) for a, b in zip(old, new))
            or any(s.get("state") in MOVING or s.get("value") is None for s in held)
            or not all(_same(s["value"], v) for s, v in zip(held, old))):
        return []
    return [(c, float(v)) for c, v in zip(channels(now), new)]


def matrix(values):
    """Position, rotation (radians, X first, then Y, Z) and scale as rows
    of a 3 x 4 matrix, as Octane takes them."""
    import math
    (tx, ty, tz), (rx, ry, rz), (sx, sy, sz) = values[:3], values[3:6], values[6:9]
    cx, sinx, cy, siny, cz, sinz = (math.cos(rx), math.sin(rx), math.cos(ry), math.sin(ry),
                                    math.cos(rz), math.sin(rz))
    return [[cz * cy * sx, (cz * siny * sinx - sinz * cx) * sy, (cz * siny * cx + sinz * sinx) * sz, tx],
            [sinz * cy * sx, (sinz * siny * sinx + cz * cx) * sy, (sinz * siny * cx - cz * sinx) * sz, ty],
            [-siny * sx, cy * sinx * sy, cy * cx * sz, tz]]


def wanted(entry, read, always=False):
    """What Octane is to put on an input, None when the file's own stays:
    {"name"} and "value", "material" (a tag), "of" and "pin" (what a
    material has there), "image", "matrix" (on top of the file's own),
    "projection" and "size", or "geometry" (a mesh's name). read(channel)
    is its value now; always: also at the value it started with."""
    source = read(entry["from"]) if entry.get("from") else None
    if source:
        source = str(source).strip()
        if is_image(source):
            return {"name": entry["name"], "image": os.path.expanduser(source),
                    "grey": entry["kind"] == "float"}
        tag, _, pin = source.rpartition(":")
        if not tag:
            tag, pin = source, ""
        return {"name": entry["name"], "of": tag, "pin": SLOTS.get(pin.strip().lower(), pin.strip())}
    values = [read(c) for c in channels(entry)]
    if any(v is None for v in values):
        return None                 # the channel was deleted
    kind, start = entry["kind"], entry["start"]
    if kind == "material":
        return {"name": entry["name"], "material": values[0]} if values[0] else None
    if kind in ("medium", "emission"):
        return {"name": entry["name"], "of": values[0], "pin": kind} if values[0] else None
    if kind == "geometry":
        return {"name": entry["name"], "geometry": values[0]} if values[0] else None
    if kind == "projection":
        n = int(round(float(values[0])))
        return {"name": entry["name"], "projection": n, "size": float(values[1])} if n > 0 else None
    if kind == "transform":
        if not always and all(_same(v, s) for v, s in zip(values, start)):
            return None
        return {"name": entry["name"], "matrix": matrix([float(v) for v in values])}
    if kind == "color":
        if not always and all(_same(v, s) for v, s in zip(values, start)):
            return None
        return {"name": entry["name"], "value": [float(v) for v in values]}
    if not always and _same(values[0], start):
        return None
    value = float(values[0])
    return {"name": entry["name"],
            "value": value >= 0.5 if kind == "bool" else int(round(value)) if kind == "int" else value}


def query_channels(docs):
    """Every channel of the proxies {item id: doc}, as Operandi's queries
    take them ("12:orbx_Paint.R")."""
    return ["%s:%s" % (item, c) for item, doc in sorted(docs.items())
            for e in doc["inputs"] for c in channels(e) + ([e["from"]] if e.get("from") else [])]


def words(name):
    """"body_trim" and "Body Trim": ["body", "trim"]."""
    return [w for w in re.split(r"[\W_]+", str(name).lower()) if w]


def _starts(name, start):
    return bool(start) and name[:len(start)] == start


def leader(inputs, name, follower=None):
    """The input that "=name" means: the one of that name, else a colour
    whose name starts with it (body: body_trim), else any that does."""
    want = words(name)
    others = [e for e in inputs if e is not follower and _starts(words(e["name"]), want)]
    return next((e for test in (lambda e: words(e["name"]) == want, lambda e: e["kind"] == "color",
                                lambda e: True) for e in others if test(e)), None)


def _follows(entry, read):
    """The name an input follows ("=body"), or None."""
    channel = entry.get("from") or (entry["channel"] if entry["kind"] in NAMED else None)
    text = str(read(channel) or "").strip() if channel else ""
    return text[1:].strip() if text.startswith("=") else None


def _led(entry, inputs, read):
    """(the input whose value counts for `entry`, None or what is missing)."""
    seen = [entry]
    while True:
        name = _follows(seen[-1], read)
        if name is None:
            return seen[-1], None
        found = leader(inputs, name, seen[-1])
        if found is None or any(found is e for e in seen):
            return None, "input " + name
        seen.append(found)


def _taken_over(entry, source, given):
    """What `source` has (`given`, as wanted() says it), for `entry`."""
    lost = {"name": entry["name"], "lost": "material on input %s for %s" % (source["name"], entry["name"])}
    if given is None:
        return None
    out = dict(given, name=entry["name"])
    if entry["kind"] in NAMED:
        tag = given.get("material") or given.get("of")
        if entry["kind"] == "geometry":
            return out if "geometry" in given else lost
        if not tag:
            return lost             # plain numbers are no material
        return ({"name": entry["name"], "material": tag} if entry["kind"] == "material"
                else {"name": entry["name"], "of": tag, "pin": entry["kind"]})
    if "material" in given:
        return {"name": entry["name"], "of": given["material"], "pin": "color"}
    if "image" in given:
        return dict(out, grey=entry["kind"] == "float")
    if "value" in given:
        value = given["value"]
        if entry["kind"] == "color" and not isinstance(value, list):
            out["value"] = [float(value)] * 3
        elif entry["kind"] == "float" and isinstance(value, list):
            out["value"] = sum(value) / len(value)
        return out
    return out if "of" in given else lost


def resolve(docs, states):
    """{item id: {"file", "inputs", "moving"}} for the sync. states: the
    answer of operandi.channel.state for query_channels(docs)."""
    values = {s.get("channel"): s for s in states or [] if isinstance(s, dict)}
    out = {}
    for item, doc in docs.items():
        def read(channel, item=item):
            return (values.get("%s:%s" % (item, channel)) or {}).get("value")

        def moves(entry, item=item):
            return any((values.get("%s:%s" % (item, c)) or {}).get("state") in MOVING for c in channels(entry))
        inputs, moving = [], False
        for e in doc["inputs"]:
            source, missing = _led(e, doc["inputs"], read)
            if missing:
                inputs.append({"name": e["name"], "lost": missing})
                continue
            moving = moving or moves(source) or moves(e)
            # one that moves always has its own value in Octane, to be keyed
            # there; one that follows needs the other's value even where that
            # is the file's, unless the file has an image there
            always = moves(source) or (source is not e and source["start"] != UNKNOWN_COLOR)
            w = wanted(source, read, always)
            w = _taken_over(e, source, w) if source is not e else w
            if w:
                inputs.append(w)
        out[item] = {"file": os.path.expanduser(doc["file"]), "inputs": inputs, "moving": moving}
        if doc["inputs"] and all((values.get("%s:%s" % (item, c)) or {}).get("value") is None
                                 for e in doc["inputs"] for c in channels(e)):
            out[item]["bare"] = True    # an instance: its source's values count
    return out


def copied_from(item, docs, values, names):
    """The mesh whose values the new mesh `item` takes: one with the same
    ORBX and inputs that has channels; of several with different values the
    one it is named after ("Lamp (2)": "Lamp"). None when that isn't clear.
    values: {"12:orbx_Paint.R": value}; names: {item id: name}."""
    def held(i):
        return [values.get(c) for c in query_channels({i: docs[i]})]
    able = [i for i in sorted(docs, key=int) if i != item and docs[i] == docs[item]
            and any(v is not None for v in held(i))]
    if len({json.dumps([v for v in held(i)]) for i in able}) > 1:
        base = re.sub(r"\s*\(\d+\)$", "", names.get(item, ""))
        able = [i for i in able if names.get(i, "") == base]
    return able[0] if able else None


def at_frame(docs, states, curves, frame):
    """resolve() at another frame: keyed channels from `curves` (the
    channels of operandi.anim.query with frames:), the rest as they are."""
    held = {}
    for c in curves or []:
        for key, value in (c.get("values") or {}).items():
            if abs(float(key) - float(frame)) < 1e-6:
                held[c.get("channel")] = value
    return resolve(docs, [dict(s, value=held.get(s.get("channel"), s.get("value"))) for s in states or []])


def with_wires(states, pieces):
    """The states with the values that links and modifiers (`pieces` of
    operandi.rig.query) put on driven channels."""
    values = {"%s:%s" % (p.get("item"), (p.get("names") or {}).get("driven")): p["value"]
              for p in pieces or [] if p.get("value") is not None}
    return [dict(s, value=values[s["channel"]]) if s.get("state") == "driven" and s.get("channel") in values
            else s for s in states]


def driven(docs, states):
    """Whether a wire moves one of the values: anim.query knows keys only."""
    names = set(query_channels(docs))
    return any(s.get("state") == "driven" and s.get("channel") in names for s in states or [])


def layer_values(v):
    """A Material layer's channels as the snapshot gives a material."""
    def rgb(name):
        return [float(v.get(name + c) or 0.0) for c in (".r", ".g", ".b")]
    out = {"albedo": rgb("diffuse_color"), "roughness": float(v.get("roughness") or 0.0),
           "metallic": float(v.get("metallic") or 0.0), "specular": float(v.get("specular_amount") or 0.0),
           "opacity": 1.0}
    if v.get("transparent_amount"):
        out.update(transmission=float(v["transparent_amount"]), transmission_color=rgb("transparent_color"),
                   transmission_ior=float(v.get("refractive_index") or 1.5))
    if v.get("luminous_intensity"):
        out.update(emission_strength=float(v["luminous_intensity"]), emission_color=rgb("luminous_color"))
    return out


def tags(proxies_now):
    """Every material the inputs name."""
    return {str(w.get("material") or w.get("of")) for p in proxies_now.values() for w in p["inputs"]
            if w.get("material") or w.get("of")}


def keys(op, frames):
    """The "proxies" part of an animation file: [{"proxy", "input", "kind",
    "values"}] for every input whose value changes. op: the proxyinputs op
    now; frames: the one of each time."""
    out = []
    for i, item in enumerate(op["items"]):
        for now in item["inputs"]:
            series = []
            for f in frames:
                at = f["items"][i] if i < len(f["items"]) and f["items"][i]["proxy"] == item["proxy"] else item
                series.append(next((w for w in at["inputs"] if w["name"] == now["name"]), now))
            if now.get("of"):
                out.append({"proxy": item["proxy"], "input": now["name"], "kind": "of", "of": now["of"],
                            "pin": now["pin"]})
            for kind in ("value", "matrix"):
                if kind in now and all(kind in w for w in series):
                    values = [w[kind] for w in series]
                    if any(v != values[0] for v in values[1:]):
                        out.append({"proxy": item["proxy"], "input": now["name"], "kind": kind, "values": values})
    return out


class Variants:
    """Which copy of an ORBX each object uses in Octane. Objects whose
    values are the same share one (0: the file as it is); a changed value
    keeps its objects' copy where it can, because only the value goes to
    Octane then, not the file again."""

    def __init__(self):
        self.last = {}          # object id -> (file key, variant)

    def assign(self, users):
        """users: {object id: (file key, inputs, own)}; own (text, a value
        moves with time): shared only with those of the same text, "" with
        everybody. -> {object id: variant}."""
        groups = {}
        for oid, (key, inputs, own) in sorted(users.items()):
            sig = json.dumps(inputs, sort_keys=True)
            groups.setdefault((key, "" if own else sig, own), []).append(oid)
        out, taken = {}, {}
        waiting = []
        # the largest group keeps a copy that several want
        for (key, sig, own), members in sorted(groups.items(), key=lambda g: (-len(g[1]), g[1])):
            if sig == "[]" and not own:
                variant = 0
            else:
                had = [self.last[o][1] for o in members if self.last.get(o, (None, 0))[0] == key]
                variant = next((v for v in had if v and v not in taken.setdefault(key, set())), None)
                if variant is None:
                    waiting.append((key, members))
                    continue
                taken[key].add(variant)
            for o in members:
                out[o] = variant
        for key, members in waiting:
            used = taken.setdefault(key, set())
            variant = 1
            while variant in used:
                variant += 1
            used.add(variant)
            for o in members:
                out[o] = variant
        self.last = {o: (users[o][0], v) for o, v in out.items()}
        return out


def inputs_op(placed):
    """The proxyinputs op for [(proxy as in the objects op, inputs)]."""
    items, seen = [], set()
    for proxy, inputs in placed:
        key = json.dumps(proxy, sort_keys=True)
        if proxy.get("variant") and key not in seen:
            seen.add(key)
            items.append({"proxy": proxy, "inputs": inputs})
    return {"op": "proxyinputs", "items": items}


def report(path):
    """Octane's out/proxy_inputs.json, or None."""
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def _stem(entry):
    """(the words that name the part, the value of its material that a
    Texture In means): "Paint Roughness" is (["paint"], "roughness")."""
    name = words(entry["name"])
    if entry.get("from") and len(name) > 1 and name[-1] in SLOTS:
        return name[:-1], SLOTS[name[-1]]
    if not entry.get("from") and len(name) > 1 and name[-1] in (entry["kind"], "material"):
        return name[:-1], "color"
    return name, "color"


def matches(inputs, tags, textures_only=False):
    """{input name: source} for the inputs that are named like one of the
    mesh's own materials: a Material In takes the material, a Texture In
    its colour ("Paint", "Paint Color") or another of its values ("Paint
    Roughness": "Paint:roughness"). The same name wins (case, spaces and
    signs aside); then a material whose name starts with the input's
    ("body": "body_white"), if no other input's name fits it better;
    then the material of the whole ("body_trim": "body")."""
    def norm(s):
        return re.sub(r"[\W_]+", "", str(s)).lower()
    tags = sorted(str(t) for t in tags)
    by_name = {norm(t): t for t in tags if norm(t)}
    stems = [_stem(e)[0] for e in inputs]

    def best(tag):
        return max((len(s) for s in stems if _starts(words(tag), s)), default=0)

    def loose(stem):
        parts = [t for t in tags if _starts(words(t), stem) and best(t) == len(stem)]
        wholes = [t for t in tags if _starts(stem, words(t))]
        return (min(parts, key=lambda t: len(words(t))) if parts
                else max(wholes, key=lambda t: len(words(t))) if wholes else None)
    out = {}
    for e in inputs:
        name, kind = norm(e["name"]), e["kind"]
        if kind in ("material", "medium", "emission"):
            ends = {} if textures_only else {"": "color", kind: "color", "material": "color"}
        elif e.get("from"):
            ends = SLOTS
        else:
            continue
        tag, slot = next(((by_name[name[:len(name) - len(word)]], slot) for word, slot in ends.items()
                          if name.endswith(word) and name[:len(name) - len(word)] in by_name), (None, None))
        if tag is None and ends:
            stem, slot = _stem(e)
            tag = loose(stem)
        if tag is not None:
            out[e["name"]] = tag if slot == "color" else "%s:%s" % (tag, slot)
    return out


def followed(entry, rules):
    """The input that `entry` follows by the mesh's rules ({"handle":
    "body"}: handle and handle_left follow body), or None."""
    fits = [k for k in rules or {} if rules[k] and _starts(words(entry["name"]), words(k))]
    return rules[max(fits, key=lambda k: len(words(k)))] if fits else None


def can_follow(entry):
    return bool(entry.get("from")) or entry["kind"] in NAMED


def follow_lines(entry, name):
    return link_line(entry, "=" + name) if entry.get("from") else set_lines(entry, "=" + name)


def describe(doc):
    if not doc:
        return "no ORBX"
    return "%s, %d input%s" % (os.path.basename(doc["file"]), len(doc["inputs"]),
                               "" if len(doc["inputs"]) == 1 else "s")
