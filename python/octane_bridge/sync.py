# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Leonard Billeke
"""What changed since the last batch, as protocol ops.

The flow of qkLiveBridge's engine.py, without Modo: compare the snapshot
with what was sent and send only the difference. A full object list goes
out when the set of objects or a shape changes (the service removes objects
that are no longer listed); a moved object alone sends an `xform` op;
camera, materials, environment and settings go out when their values
change. The first batch starts with `reset`.
"""
import json

from . import objfile, ops


def _sig(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


class Sync:
    def __init__(self, exchange, scale=0.5, max_samples=None):
        self.exchange = exchange
        self.scale = scale
        self.max_samples = max_samples
        self.started = False
        self.sent = {}            # "camera" / "settings" / "environment" / "mat <tag>" -> signature
        self.objects = None       # signature of the last object list
        self.xforms = {}          # id -> matrix
        self.mesh_keys = {}       # id -> (shape signature, key, file)
        self.by_revision = {}     # shape signature -> (key, file): instances share one

    def needs_geometry(self, snap):
        """Ids of the meshes whose shape this Sync hasn't written yet (shown
        ones and the sources of scatters): ask the scene for their geometry
        before collect(). A shape another mesh already has (an instance)
        needs none."""
        sources = {sc.get("source") for sc in snap.get("scatters") or []}
        out = []
        for m in snap.get("meshes") or []:
            if "points" in m or not (m.get("visible", True) or m["id"] in sources):
                continue
            rev = m.get("revision")
            if rev is not None and rev in self.by_revision:
                continue
            cached = self.mesh_keys.get(m["id"])
            if rev is None or not cached or cached[0] != rev:
                out.append(m["id"])
        return out

    def _mesh_file(self, m):
        """The mesh's OBJ, written once per content. The shape signature
        avoids building the text again when only the place changed, and
        lets instances of one mesh share its file."""
        shape = m.get("revision")
        cached = self.mesh_keys.get(m["id"])
        if shape is not None and cached and cached[0] == shape:
            return cached[1], cached[2]
        if shape is not None and shape in self.by_revision and "points" not in m:
            key, rel = self.by_revision[shape]
            self.mesh_keys[m["id"]] = (shape, key, rel)
            return key, rel
        if "points" not in m:
            raise ValueError("mesh %s: no geometry in the snapshot (see needs_geometry)" % m["id"])
        text, _tags = objfile.to_obj(m)
        key = objfile.content_key(text)
        rel = self.exchange.write_mesh(key, text)
        self.mesh_keys[m["id"]] = (shape, key, rel)
        if shape is not None:
            self.by_revision[shape] = (key, rel)
        return key, rel

    def _changed(self, name, op):
        s = _sig(op)
        if self.sent.get(name) == s:
            return False
        self.sent[name] = s
        return True

    def collect_view(self, snap):
        """Only the settings and camera ops: while Octane plays a baked
        animation, nothing else may be set over its animators."""
        out = []
        render = snap.get("render", {})
        op = ops.settings_op(render, self.scale, self.max_samples)
        if self._changed("settings", op):
            out.append(op)
        if snap.get("camera"):
            op = ops.camera_op(snap["camera"], render)
            if self._changed("camera", op):
                out.append(op)
        return out

    def collect(self, snap):
        """The ops that bring Octane to `snap`; [] when nothing changed."""
        out = []
        if not self.started:
            out.append({"op": "reset"})
            self.started = True
        render = snap.get("render", {})
        op = ops.settings_op(render, self.scale, self.max_samples)
        if self._changed("settings", op):
            out.append(op)
        if snap.get("camera"):
            op = ops.camera_op(snap["camera"], render)
            if self._changed("camera", op):
                out.append(op)
        # materials before objects: a new mesh wires itself to existing pins
        for tag, mat in sorted((snap.get("materials") or {}).items()):
            op = ops.material_op(tag, mat)
            if self._changed("mat " + tag, op):
                out.append(op)
        op = ops.environment_op(snap.get("environment"))
        if self._changed("environment", op):
            out.append(op)
        if "outputs" in snap:       # Render Outputs -> Octane render passes
            op = ops.aovs_op(snap["outputs"])
            if self._changed("aovs", op):
                out.append(op)
        if "lights" in snap:        # an Operandi that lists its lights
            op = ops.lights_op(snap["lights"])
            if self._changed("lights", op):
                out.append(op)

        items = []
        for m in snap.get("meshes") or []:
            if not m.get("visible", True):
                continue
            key, rel = self._mesh_file(m)
            item = {"id": str(m["id"]), "key": key, "file": rel,
                    "matrix": ops.octane_matrix(m["world"]), "subd": 0}
            layer = ops.object_layer(m.get("render"))
            if layer:
                item["layer"] = layer
            items.append(item)
        shape_sig = _sig([(o["id"], o["key"], o.get("layer")) for o in items])
        if shape_sig != self.objects:
            self.objects = shape_sig
            out.append({"op": "objects", "items": items})
            self.xforms = {o["id"]: o["matrix"] for o in items}
        else:
            moved = [{"id": o["id"], "matrix": o["matrix"]} for o in items
                     if self.xforms.get(o["id"]) != o["matrix"]]
            if moved:
                out.append({"op": "xform", "items": moved})
                for o in moved:
                    self.xforms[o["id"]] = o["matrix"]
        if "scatters" in snap:      # an Operandi that sends Replicators
            meshes = {m["id"]: m for m in snap.get("meshes") or []}
            scatters = []
            for sc in snap["scatters"]:
                src = meshes.get(sc.get("source"))
                if src is None:
                    continue
                key, rel = self._mesh_file(src)
                scatters.append({"id": sc["id"], "key": key, "file": rel, "subd": 0,
                                 "matrices": [ops.octane_matrix(r) for r in sc["matrices"]]})
            op = {"op": "scatters", "items": scatters}
            if self._changed("scatters", op):
                out.append(op)
        return out

    def push(self, snap):
        """Collects and sends one batch. Returns the batch's gen, or None when
        nothing changed."""
        return self.exchange.send(self.collect(snap))

    def forget(self):
        """After the service restarted (another Octane project): send all again."""
        self.__init__(self.exchange, self.scale, self.max_samples)
