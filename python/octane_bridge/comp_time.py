# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Leonard Billeke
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

# Values of a layer that can hold keys: (key, user channel type, min, max).
KEYABLE = (
    ("opacity", "float", 0.0, 1.0),
    ("amount", "float", None, None),
    ("on", "boolean", None, None),
)
KEYABLE_NAMES = tuple(k[0] for k in KEYABLE)

# The tag that marks the item holding the channels.
HOLDER_TAG = "octaneCompositor"
HOLDER_KIND = "octane_bridge.compositor"


def channel(layer_id, key):
    return "%s_%s" % (layer_id, key)


def channel_spec(key):
    for k in KEYABLE:
        if k[0] == key:
            return k
    raise ValueError("keyable values: " + ", ".join(KEYABLE_NAMES))


def keyed(comps):
    """{channel name: (layer, key)} for every value that has keys."""
    out = {}
    for c in comps or ():
        for layer in c.get("layers", ()):
            for key in layer.get("keys", ()):
                out[channel(layer["id"], key)] = (layer, key)
    return out


def timed(comps):
    """Whether anything in the comps changes with time."""
    return any(layer.get("keys") or layer.get("start") is not None or layer.get("end") is not None
               for c in comps or () for layer in c.get("layers", ()))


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
    for c in out:
        for layer in c.get("layers", ()):
            for key in layer.get("keys", ()):
                v = values.get(channel(layer["id"], key))
                if v is not None:
                    layer[key] = _value(key, v)
            if frame is not None and not in_range(layer, frame):
                layer["on"] = False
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
