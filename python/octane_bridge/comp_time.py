# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""The compositor over time: keys on a layer's values and the frames a
layer is on.

Keys are ordinary Operandi keys. A layer value that is animated gets a
user channel on the scene's "Octane Compositor" item (`<layer id>_<value>`,
e.g. c1l2_opacity), so Operandi's timeline, dope sheet and graph editor
show the keys, move them, undo them and save them with the scene, as
qkLiveBridge keeps its compositor keys as Modo keys on the layer groups.
The kit reads the values at the current time (operandi.anim.query) and
sends the comps again when they change; an animation render reads them
at every frame.

A layer's `start` and `end` (frames, either may be missing) are the bar
of the layer: outside them the layer is off for Octane.
"""
import copy

# Values that can hold keys: (key, user channel type, min, max). Besides
# these, every number of a layer, effect or mask can: its Octane pins
# (`pin_<name>`) and a mask's feather and expand.
KEYABLE = (
    ("opacity", "float", 0.0, 1.0),
    ("amount", "float", None, None),
    ("on", "boolean", None, None),
)
KEYABLE_NAMES = tuple(k[0] for k in KEYABLE)
PIN = "pin_"
# A drawn mask's box, each side a part of the picture (0..1 from its top
# left), so a rectangle or ellipse can move and grow over time (Leo,
# 2026-12-15: animatable paths).
BOX_KEYS = ("boxLeft", "boxTop", "boxRight", "boxBottom")

# The tag that marks the item holding the channels.
HOLDER_TAG = "octaneCompositor"
HOLDER_KIND = "octane_bridge.compositor"


def channel(layer_id, key):
    return "%s_%s" % (layer_id, key)


def channel_spec(key):
    for k in KEYABLE:
        if k[0] == key:
            return k
    if key.startswith(PIN) or key in ("feather", "expand"):
        return (key, "float", None, None)
    if key in BOX_KEYS:
        return (key, "float", 0.0, 1.0)
    from . import comp_image
    if key in comp_image.PLACEMENT_KEYS:
        return (key, "float", None, None)
    raise ValueError("keyable values: %s, feather, expand or %s<pin>" % (", ".join(KEYABLE_NAMES), PIN))


def targets(comps):
    """Every layer, effect and mask of the comps (what can hold keys)."""
    for c in comps or ():
        for layer in c.get("layers", ()):
            yield layer
            for child in list(layer.get("effects") or ()) + list(layer.get("masks") or ()):
                yield child


def get(target, key):
    """A value of a layer, effect or mask by its key."""
    if key.startswith(PIN):
        return (target.get("pins") or {}).get(key[len(PIN):], 0.0)
    if key in BOX_KEYS:
        return float((target.get("box") or [0.0, 0.0, 1.0, 1.0])[BOX_KEYS.index(key)])
    from . import comp_image
    if key in comp_image.PLACEMENT_KEYS:
        return comp_image.placement(target)[key]
    return target.get(key, 1.0 if key == "opacity" else 0.0)


def put(target, key, value):
    if key.startswith(PIN):
        target.setdefault("pins", {})[key[len(PIN):]] = float(value)
    elif key in BOX_KEYS:
        box = list(target.get("box") or [0.0, 0.0, 1.0, 1.0])
        box[BOX_KEYS.index(key)] = max(0.0, min(1.0, float(value)))
        target["box"] = box
    else:
        target[key] = _value(key, value)


def keyed(comps):
    """{channel name: (target, key)} for every value that has keys."""
    out = {}
    for t in targets(comps):
        for key in t.get("keys", ()):
            out[channel(t["id"], key)] = (t, key)
    return out


def timed(comps):
    """Whether anything in the comps changes with time."""
    return any(t.get("keys") or t.get("start") is not None or t.get("end") is not None
               for t in targets(comps))


def read_query(answer, holder):
    """From operandi.anim.query item:<holder>: (frame, {channel name: value
    now}, {channel name: {frame: value}})."""
    now, at = {}, {}
    if not isinstance(answer, dict):
        return None, now, at
    prefix = "%s:" % holder
    for ch in answer.get("channels") or ():
        name = str(ch.get("channel", ""))
        if not name.startswith(prefix):
            continue
        name = name[len(prefix):]
        if ch.get("now") is not None:
            now[name] = ch["now"]
        values = ch.get("values") or {}
        at[name] = {float(f): v for f, v in values.items() if v is not None}
    return answer.get("frame"), now, at


def _value(key, v):
    if key == "on":
        return bool(round(float(v)))
    if key == "opacity":
        return max(0.0, min(1.0, float(v)))
    return float(v)


def at_time(comps, frame, values):
    """The comps as Octane gets them at `frame`: keyed values from `values`
    ({channel name: value}), and layers outside their start..end off."""
    out = copy.deepcopy(comps or [])
    for t in targets(out):
        for key in t.get("keys", ()):
            v = values.get(channel(t["id"], key))
            if v is not None:
                put(t, key, v)
        if frame is not None and not in_range(t, frame):
            t["on"] = False
    return out


def in_range(layer, frame):
    start, end = layer.get("start"), layer.get("end")
    if start is not None and frame < float(start) - 1e-6:
        return False
    if end is not None and frame > float(end) + 1e-6:
        return False
    return True


def values_at(at, frame):
    """{channel name: value at frame} from read_query's third value."""
    out = {}
    for name, by_frame in at.items():
        if frame in by_frame:
            out[name] = by_frame[frame]
        else:
            for f, v in by_frame.items():
                if abs(f - frame) < 1e-6:
                    out[name] = v
                    break
    return out


def set_range(layer, start=None, end=None):
    """start/end: a frame, or "" / "none" to clear."""
    for key, v in (("start", start), ("end", end)):
        if v is None:
            continue
        text = str(v).strip().lower()
        if text in ("", "none", "-"):
            layer.pop(key, None)
        else:
            layer[key] = float(text)
    s, e = layer.get("start"), layer.get("end")
    if s is not None and e is not None and e < s:
        layer["start"], layer["end"] = e, s


def range_text(layer):
    s, e = layer.get("start"), layer.get("end")
    if s is None and e is None:
        return ""
    fmt = lambda v: "" if v is None else ("%g" % v)
    return " [%s..%s]" % (fmt(s), fmt(e))


def keys_text(layer):
    keys = layer.get("keys") or ()
    return " (keys: %s)" % ", ".join(keys) if keys else ""


def channel_keys(answer, holder):
    """{channel name: [key frames]} from operandi.anim.query."""
    out = {}
    if not isinstance(answer, dict):
        return out
    prefix = "%s:" % holder
    for ch in answer.get("channels") or ():
        name = str(ch.get("channel", ""))
        if name.startswith(prefix):
            out[name[len(prefix):]] = [float(k["frame"]) for k in ch.get("keys") or ()
                                       if isinstance(k, dict) and k.get("frame") is not None]
    return out


def key_frames(answer, holder, comps):
    """{layer, effect or mask id: [frames with keys]} for the stack."""
    by_channel = channel_keys(answer, holder)
    out = {}
    for t in targets(comps):
        frames = set()
        for key in t.get("keys", ()):
            frames.update(by_channel.get(channel(t["id"], key), ()))
        if frames:
            out[t["id"]] = sorted(frames)
    return out
