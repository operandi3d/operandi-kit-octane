# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Animation for Octane: the scene sampled at several times, written as the
animation file the service's `animate` and `export` ops read (the format in
OperandiLiveBridge_service.lua, "animation"):

    {fps, times, objects: {id: [matrix per time]}, camera: {pin: [value per
     time]}, lights: {id: {matrix: [...], power: [...], color: [...]}},
     meshes: {id: {files: [obj per time], vels: [speeds per time], subd}}, scatters: {id: {count,
     values}}, materials: {tag: {"@root": {pin: {type, values}}}},
     visibility: {"obj": {id: [shown per time]}},
     proxies: [{proxy, input, kind: "value" or "matrix", values}]}

Only what changes between the samples goes in. The same sampling serves
the whole timeline (Animation Live, an animated ORBX) and the few moments
around the current time that motion blur needs. `scene` is any object with
snapshot(geometry=None, time=None), so the tests run without Operandi."""
import json
import os
import time as _time

from . import mesh_lights, objfile, ops

# Camera pins the animate op keys on Octane's camera (the booleans aren't).
CAMERA_PINS = ("pos", "target", "up", "fov", "lensShift", "aperture", "focalDepth", "scale")

# Material values keyed on the Universal material's pins of the same name.
MATERIAL_PINS = ("albedo", "roughness", "metallic", "specular", "opacity")

# Shutter alignment as Octane numbers it.
ALIGNMENTS = {"before": 1, "center": 2, "after": 3}


def frame_times(time_info, start=None, end=None, step=1):
    """Seconds of every `step`th frame from start to end (seconds, the
    scene's range when left out)."""
    fps = float(time_info.get("fps") or 24.0)
    t0 = time_info.get("start", 0.0) if start is None else start
    t1 = time_info.get("end", t0) if end is None else end
    f0, f1 = int(round(t0 * fps)), int(round(t1 * fps))
    return [f / fps for f in range(f0, f1 + 1, max(1, int(step)))]


def shutter_offsets(shutter, alignment, fps):
    """Times (s, from the frame) motion is sampled at for blur; shutter is
    in frames (0.5 = half a frame), alignment 1 before, 2 centred, 3 after."""
    s = float(shutter) / float(fps or 24.0)
    if alignment == 1:
        return [-s, 0.0]
    if alignment == 2:
        return [-s / 2.0, 0.0, s / 2.0]
    return [0.0, s]


def _varies(values):
    first = json.dumps(values[0], sort_keys=True)
    return any(json.dumps(v, sort_keys=True) != first for v in values[1:])


def scene_signature(snap, skip_camera=False):
    """What decides the picture apart from the time: a baked frame whose
    signature equals the scene's now needs nothing but a time change."""
    keep = {k: v for k, v in snap.items() if k not in ("time", "render")}
    if skip_camera:
        keep.pop("camera", None)
    return json.dumps(keep, sort_keys=True, separators=(",", ":"))


def frame_key(t, fps):
    return int(round(float(t) * float(fps or 24.0)))


# Where a light's values sit on its nodes in Octane ("light", its emission
# "em", its object layer "layer"), by their place in a `lights` entry.
_LIGHT_VALUES = ((None, "spread", "light", "analyticLightSpreadAngle"),
                 (None, "hardness", "light", "analyticLightSpreadCutoffHardness"),
                 ("spot", None, "light", None), ("pins", None, "light", None),
                 ("emission", None, "em", None), ("layer", None, "layer", None))


def _light_pins(series):
    """The settings of one light that change over the `series` of its
    entries, as {node: {pin: values}}; a switch is 0 or 1. Its power goes
    the older way. A light that becomes another kind of light in between
    keeps its first settings: Octane has no key for that."""
    if len({e.get("kind") for e in series}) != 1:
        return {}
    out = {}
    for group, key, node, pin in _LIGHT_VALUES:
        held = [(e.get(group) or {}) if group else e for e in series]
        for name in [key] if key else sorted(held[0]):
            values = [h.get(name) for h in held]
            if (group, name) == ("emission", "power") or not all(isinstance(v, (bool, int, float)) for v in values):
                continue
            if _varies(values):
                out.setdefault(node, {})[pin or name] = [float(v) for v in values]
    return out


def sample(scene, times, exchange, camera="varying", progress=None, lights=None):
    """Samples `scene` at `times`. camera: "varying" keys only the camera
    values that change, "always" keys all of them (an export whose live
    camera is the 3D view), "none" leaves the camera out. lights: gives a
    snapshot's `lights` op as the scene sends it (Sync.light_items), so
    that the keys fit the lights in Octane. Returns (anim, signatures by
    frame number)."""
    snaps = []
    for i, t in enumerate(times):
        snaps.append(scene.snapshot(time=t))
        if progress:
            progress(i + 1, len(times))
    fps = float((snaps[0].get("time") or {}).get("fps") or 24.0) if snaps else 24.0
    anim = {"fps": fps, "times": list(times)}
    sigs = {frame_key(t, fps): scene_signature(s, skip_camera=camera == "none")
            for t, s in zip(times, snaps)}
    if len(times) < 2:
        return anim, sigs

    # objects that move; a mesh shown at any of the times counts
    objects = {}
    ids = []
    for s in snaps:
        for m in s.get("meshes") or []:
            if m.get("visible", True) and m["id"] not in ids:
                ids.append(m["id"])
    # where each is, by its id in Octane; the shape of a mesh light may be
    # where the light is
    placed = [{oid: world for oid, m, light, world in mesh_lights.places(s)
               if world and (light or m["id"] in ids)} for s in snaps]
    for oid in dict.fromkeys(oid for of_frame in placed for oid in of_frame):
        mats = []
        for of_frame in placed:
            world = of_frame.get(oid)
            mats.append(ops.octane_matrix(world) if world else mats[-1] if mats else None)
        if None not in mats and _varies(mats):
            objects[oid] = mats
    if objects:
        anim["objects"] = objects

    # the camera
    if camera != "none" and all(s.get("camera") for s in snaps):
        cams = [ops.camera_op(s["camera"], s.get("render", {})) for s in snaps]
        keyed = {}
        for pin in CAMERA_PINS:
            values = [c.get(pin) for c in cams]
            if None in values:
                continue
            if camera == "always" or _varies(values):
                keyed[pin] = values
        if keyed:
            anim["camera"] = keyed

    # lights that move or change their power or their Octane settings
    items = lights or (lambda s: ops.lights_op(s.get("lights"), skip=ops.sun_light(snaps[0])))
    entries = [{e["id"]: e for e in items(s)["items"]} if s.get("lights") else {} for s in snaps]
    lights = {}
    first = entries[0]
    for lid in first:
        mats, powers, colours = [], [], []
        for of_frame in entries:
            e = of_frame.get(lid) or first[lid]
            mats.append(e["matrix"])
            powers.append((e.get("emission") or {}).get("power", 1.0))
            colours.append(e.get("color") or [1.0, 1.0, 1.0])
        entry = {}
        if _varies(mats):
            entry["matrix"] = mats
        if _varies(powers):
            entry["power"] = powers
        if _varies(colours):
            entry["color"] = colours
        pins = _light_pins([of_frame.get(lid) or first[lid] for of_frame in entries])
        if pins:
            entry["pins"] = pins
        if entry:
            lights[lid] = entry
    if lights:
        anim["lights"] = lights

    # visibility that changes over the times (keyed, or through a parent)
    shown = {}
    for mid in ids:
        series = [next((bool(m.get("visible", True)) for m in s.get("meshes") or []
                        if m["id"] == mid), False) for s in snaps]
        if _varies(series):
            shown[str(mid)] = series
    if shown:
        anim["visibility"] = {"obj": shown}

    # material values that change (not the ones an image or OSL shader drives)
    materials = {}
    for tag in sorted((snaps[0].get("materials") or {})):
        mats = [(s.get("materials") or {}).get(tag) or {} for s in snaps]
        pins = {}
        if any(m.get("transmission") for m in mats):
            continue        # glass: Octane's values are worked out from several (ops)
        for key in MATERIAL_PINS:
            if any(m.get(key + "_tex") or m.get(key + "_osl") for m in mats):
                continue
            values = [m.get(key) for m in mats]
            if None in values or not _varies(values):
                continue
            if key == "albedo":
                pins[key] = {"type": "list", "values": [json.dumps([float(c) for c in v]) for v in values]}
            else:
                pins[key] = {"type": "float", "values": [json.dumps(float(v)) for v in values]}
        if pins:
            materials[objfile.pin_name(tag)] = {"@root": pins}
    if materials:
        anim["materials"] = materials

    # the values on the inputs of ORBX proxies (proxies.py)
    ask = getattr(scene, "proxy_keys", None)
    keyed = ask([t * fps for t in times]) if ask else []
    for link in keyed:
        # a material's value that moves, on the inputs linked to it
        if link["kind"] == "of":
            pin = ("albedo" if link["pin"] == "color" else link["pin"])
            series = materials.get(link["of"], {}).get("@root", {}).get(pin)
            link.update(kind="value", values=[json.loads(v) for v in series["values"]] if series else None)
    keyed = [{k: v for k, v in e.items() if k not in ("of", "pin")} for e in keyed if e.get("values")]
    if keyed:
        anim["proxies"] = keyed

    # meshes whose shape changes: an OBJ per sample
    bending = []
    for mid in ids:
        revs = [next((m.get("revision") for m in s.get("meshes") or [] if m["id"] == mid), None)
                for s in snaps]
        # a mesh with its own speeds (a velocity map) blurs even when still
        own = any(m.get("velocity") for s in snaps for m in s.get("meshes") or [] if m["id"] == mid)
        if own or (None not in revs and _varies(revs)):
            bending.append(mid)
    if bending:
        meshes = _bending_meshes(scene, bending, times, exchange)
        if meshes:
            anim["meshes"] = meshes

    # Replicators: every copy's matrix per sample, copy by copy
    scatters = {}
    for sc in snaps[0].get("scatters") or []:
        series = []
        for s in snaps:
            hit = next((x for x in s.get("scatters") or [] if x["id"] == sc["id"]), None)
            series.append([ops.octane_matrix(r) for r in hit["matrices"]] if hit else None)
        if None in series or len({len(x) for x in series}) != 1 or not _varies(series):
            continue
        count = len(series[0])
        values = [series[i][e] for e in range(count) for i in range(len(times))]
        scatters[sc["id"]] = {"count": count, "values": values}
    if scatters:
        anim["scatters"] = scatters
    return anim, sigs


def _bending_meshes(scene, bending, times, exchange):
    """{id: {files: [obj per time], vels: [speeds per time], subd}} for the
    meshes whose shape changes: an OBJ per sample, and each point's speed
    (metres per second, the item's own space) for deformation blur."""
    meshes, last = {}, {}
    for i, t in enumerate(times):
        snap = scene.snapshot(geometry=bending, time=t)
        for m in snap.get("meshes") or []:
            if m["id"] in bending and "points" in m and m.get("polygons"):
                text, _ = objfile.to_obj(m)
                rel = exchange.write_mesh(objfile.content_key(text), text)
                entry = meshes.setdefault(str(m["id"]), {"files": [], "vels": [], "subd": 0})
                entry["files"].append(rel)
                if m.get("velocities") and len(m["velocities"]) == len(m["points"]):
                    # the mesh's own speeds (a MeshOp's or a simulation's map)
                    data = objfile.float_bytes(m["velocities"])
                    entry["vels"].append(exchange.write_mesh(objfile.bytes_key(data), data, ext="vel"))
                    entry["own"] = True
                    continue
                prev = last.get(str(m["id"]))
                if prev is not None and len(prev[1]) == len(m["points"]) and t > prev[0]:
                    entry["vels"].append(_speeds(exchange, prev[1], m["points"], t - prev[0]))
                last[str(m["id"])] = (t, m["points"])
    out = {}
    for k, v in meshes.items():
        if len(v["files"]) != len(times):
            continue
        if v.pop("own", False) and len(v["vels"]) == len(times):
            out[k] = v
            continue
        if v["vels"] and len(v["vels"]) == len(times) - 1:
            v["vels"].append(v["vels"][-1])     # the last sample keeps the speed before it
        else:
            del v["vels"]
        out[k] = v
    return out


def _speeds(exchange, before, after, dt):
    """Each point's speed from `before` to `after`, dt seconds apart, as a
    float32 file; its path."""
    data = objfile.float_bytes([((b[0] - a[0]) / dt, (b[1] - a[1]) / dt, (b[2] - a[2]) / dt)
                                for a, b in zip(before, after)])
    return exchange.write_mesh(objfile.bytes_key(data), data, ext="vel")


def velocity_op(anim, t):
    """The velocity op for time `t`: the sample's OBJ with its points'
    speeds, for Octane's deformation blur. None without bending meshes."""
    times = (anim or {}).get("times") or []
    if not times:
        return None
    i = min(range(len(times)), key=lambda k: abs(times[k] - t))
    items = [{"id": mid, "obj": m["files"][i], "vel": m["vels"][i], "subd": m.get("subd", 0)}
             for mid, m in sorted(((anim or {}).get("meshes") or {}).items()) if m.get("vels")]
    return {"op": "velocity", "items": items} if items else None


def is_animated(anim):
    return any(k in anim for k in ("objects", "camera", "lights", "meshes", "scatters",
                                   "materials", "visibility", "proxies"))


def write(exchange, anim, name=None):
    """Writes the animation file into the bridge folder; its path there."""
    folder = os.path.join(exchange.root, "anim")
    os.makedirs(folder, exist_ok=True)
    name = name or "anim-%d.json" % int(_time.time() * 1000)
    path = os.path.join(folder, name)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(anim, f, separators=(",", ":"))
    os.replace(tmp, path)
    return "anim/" + name
