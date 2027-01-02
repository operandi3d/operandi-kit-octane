# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""What changed since the last batch, as protocol ops.

The flow of qkLiveBridge's engine.py, without Modo: compare the snapshot
with what was sent and send only the difference. A full object list goes
out when the set of objects or a shape changes (the service removes objects
that are no longer listed); a moved object alone sends an `xform` op;
camera, materials, environment and settings go out when their values
change. The first batch starts with `reset`.

Meshes whose visibility changes over the time range (`keyed_vis`, found
when the animation is sampled) go to Octane even while hidden, behind a
visibility switch, as in qkLiveBridge: a time change then only flips the
switch (`visibility` op), and an animation keys it.
"""
import json
import os

from . import (light_link, light_settings, materials, mesh_lights, objfile, ops, pages, plugin, proxies,
               textures)


def _sig(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


# Points files of a deforming mesh kept on disk (points and normals of the
# last few changes): older ones Octane has read long before, as batches go
# in order and a tick is 0.1 s.
POINTS_KEPT = 8


class Sync:
    def __init__(self, exchange, scale=0.5, max_samples=None):
        self.exchange = exchange
        self.scale = scale
        self.max_samples = max_samples
        self.kernel = None        # Octane's kernel type (ops.KERNELS), None: path tracing
        # Solo Node: {"node": layer id, "kind": its kind, "near": layer ids of its group, "tag":
        # the group's tag}. Only what goes to Octane changes, never the scene.
        self.solo = None
        self.solo_shown = False   # Octane had the info channels for it
        self.solo_tree = None     # its texture, None while there is nothing to show
        self.node_values = {}     # the settings pages' values (pages.py), page -> {key: value}
        self.sparse_seen = set()  # SPARSE fields sent once (pages.node_ops)
        self.light_values = {}    # what an older kit kept in the lights' tags, by light id (light_settings.py)
        self.link_rules = []      # the lights' own linking as last sent (light_link.assign)
        self.link_note = ""       # what of it Octane couldn't take
        self.link_masks = {}      # the Light Linking panel's masks by mesh id (light_link.py)
        # ORBX proxies (proxies.py): {mesh id: {"file", "inputs", "moving"}},
        # and where they were placed last: [(object id, mesh id, proxy)]
        self.proxies = {}
        self.proxy_users = []
        self.proxy_variants = proxies.Variants()
        self.proxy_known = set()    # the material tags Octane has
        self.proxy_shapes = {}      # mesh name -> (key, file), for Geometry In
        self.proxy_note = ""        # what an input names and isn't there
        self.dome_note = ""         # why the dome lights aren't in the picture
        # materials no shown mesh has, that an input names: {tag: values as
        # in the snapshot} (Operandi's snapshot leaves them out)
        self.loose_materials = {}
        # whether the render view reads Octane's shared frame (kit.toml `shared`)
        self.shared_view = False
        # a render's frame: not held to the size the render view can show
        self.full_size = False
        self.transparent = False
        self.resets = 0         # resets sent: each takes the comps with it
        self.started = False
        self.sent = {}            # "camera" / "settings" / "environment" / "mat <tag>" -> signature
        self.objects = None       # signature of the last object list
        self.xforms = {}          # id -> matrix
        self.mesh_keys = {}       # id -> (shape signature, key, file)
        # id -> (polygons, tags, uvs, point count, OBJ key, OBJ file, points
        # key, cuts): a mesh
        # that keeps these and only moves its points goes as points alone
        self.topology = {}
        self.deform = {}          # id -> {"base", "obj", "nrm"} for points-only files
        self.points_files = {}    # id -> its last points files, oldest first (POINTS_KEPT)
        self.by_revision = {}     # shape signature -> (key, file): instances share one
        self.mesh_tags = {}       # id -> material tags of its geometry (once read)
        self.keyed_vis = set()    # mesh ids (str) whose visibility is animated
        self.aov_values = {}      # the render passes last collected (aovs op values)
        self.vis = {}             # id -> shown, for those
        self.expect = {}          # what Octane should have now (selftest.expect)
        self.light_entries = []   # the `lights` items last collected
        self.geometry_keys = {}   # mesh item id (text) -> its geometry's key
        self.mesh_labels = {}     # geometry key -> the name Octane shows
        self.textures = textures.Finder(getattr(exchange, "root", None))
        # A scene made with Octane's plug-in for the reference (plugin.py):
        # its records and the snapshot summary they were read for.
        self.plugin = None
        self.plugin_key = None

    def needs_geometry(self, snap):
        """Ids of the meshes whose shape this Sync hasn't written yet (shown
        ones and the sources of scatters): ask the scene for their geometry
        before collect(). A shape another mesh already has (an instance)
        needs none."""
        sources = {sc.get("source") for sc in snap.get("scatters") or []}
        names = self._geometry_names()
        if names:
            sources |= {m["id"] for m in snap.get("meshes") or [] if m.get("name") in names}
        sources |= set(mesh_lights.by_mesh(snap))       # a hidden mesh glows too
        out = []
        for m in snap.get("meshes") or []:
            shown = self._renders(m) or str(m["id"]) in self.keyed_vis
            if "points" in m or not (shown or m["id"] in sources):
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
            self._forget_topology(m["id"])
            return key, rel
        if "points" not in m:
            raise ValueError("mesh %s: no geometry in the snapshot (see needs_geometry)" % m["id"])
        if not m.get("polygons"):
            # points only (a Replicator's point source): Octane can't load an
            # OBJ without faces and stops on a "File Load Error" dialog, and
            # there is nothing to render anyway
            self.mesh_keys[m["id"]] = (shape, None, None)
            self._forget_topology(m["id"])
            if shape is not None:
                self.by_revision[shape] = (None, None)
            return None, None
        moved = self._points_only(m, cached)
        if moved is not None:
            key, rel = moved
            self.mesh_keys[m["id"]] = (shape, key, rel)
            return key, rel
        text, tags = objfile.to_obj(m)
        self.mesh_tags[m["id"]] = list(tags)
        key = objfile.content_key(text)
        rel = self.exchange.write_mesh(key, text)
        self.mesh_keys[m["id"]] = (shape, key, rel)
        self.topology[m["id"]] = (m["polygons"], m.get("tags"), m.get("uvs"), len(m["points"]), key, rel,
                                  self._points_key(m), m.get("cuts"))
        self.deform.pop(str(m["id"]), None)
        if shape is not None:
            self.by_revision[shape] = (key, rel)
        return key, rel

    def compact_meshes(self, anim=None):
        """The export op's `compact`: smaller files for the meshes Octane has
        and for the ones `anim` shows frame by frame ({} on a service too old
        to know it is harmless: it is ignored)."""
        from . import fbxfile
        frames = [f for m in ((anim or {}).get("meshes") or {}).values() if not m.get("subd") for f in m["files"]]
        return fbxfile.compact(self.exchange.root, [c[2] for c in self.mesh_keys.values()] + frames)

    def _forget_topology(self, mid):
        """The mesh now shows a file it didn't write itself (another shape's,
        by its revision: an undo, an instance): its kept polygons and its
        last file are no longer one shape, so its next points change can't
        build on them (funk, 2026-12-18: broken shading until Sync)."""
        self.topology.pop(mid, None)
        self.deform.pop(str(mid), None)

    def _points_only(self, m, cached):
        """(key, file) of a binary points file when the mesh kept its
        polygons, tags and UVs and only its points (and normals) moved: a
        deforming mesh then costs a fifth of an OBJ per frame (measured in
        Octane, 2026-12-15: 27 ms against 130 ms for 100k points). None
        when it changed otherwise."""
        top = self.topology.get(m["id"])
        if top is None or cached is None or cached[1] is None:
            return None
        polygons, tags, uvs, count, obj_key, obj_rel, first, cuts = top
        if len(m["points"]) != count or m.get("tags") != tags or m.get("uvs") != uvs \
                or m["polygons"] != polygons or m.get("cuts") != cuts:
            return None
        pts = objfile.float_bytes(m["points"])
        nrm = objfile.float_bytes(objfile.corner_values(m, m["normals"])) if m.get("normals") else None
        if objfile.bytes_key(pts + (nrm or b"")) == first:
            # back to (or still) the shape of the OBJ
            self.deform.pop(str(m["id"]), None)
            return obj_key, obj_rel
        key = objfile.bytes_key(obj_key.encode("ascii") + pts + (nrm or b""))
        rel = self.exchange.write_mesh(key, pts, ext="pts")
        nrm_rel = self.exchange.write_mesh(key, nrm, ext="nrm") if nrm is not None else None
        # sent again as it was (the scene opened again, a new one with the
        # same mesh): the base is its OBJ, a mesh can't be built on itself
        base = cached[1] if cached[1] != key else obj_key
        self.deform[str(m["id"])] = {"base": base, "obj": obj_rel, "nrm": nrm_rel, "count": count}
        self._drop_old_points(str(m["id"]), [rel] + ([nrm_rel] if nrm_rel else []))
        return key, rel

    def _drop_old_points(self, mid, rels):
        """A deforming mesh writes a points file per change: the ones Octane
        has surely read (older than the last POINTS_KEPT) go."""
        import os
        kept = self.points_files.setdefault(mid, [])
        for rel in rels:
            if rel not in kept:
                kept.append(rel)
        while len(kept) > POINTS_KEPT:
            try:
                os.remove(os.path.join(self.exchange.root, kept.pop(0)))
            except OSError:
                pass

    @staticmethod
    def _points_key(m):
        pts = objfile.float_bytes(m["points"])
        return objfile.bytes_key(pts + (objfile.float_bytes(objfile.corner_values(m, m["normals"]))
                                        if m.get("normals") else b""))

    def _link_layer(self, item):
        """The object layer's pins that say which lights light a mesh and
        whose shadows it casts: the lights' own linking and the panel's."""
        mask = light_link.mask_of(item, self.link_rules, self.link_masks.get(str(item)))
        sets = light_link.sets_of(item, self.link_rules)
        return dict({} if mask is None else {"lightPassMask": mask}, **({"traceSets": sets} if sets else {}))

    def _scatters_same(self, snap, proxy=None):
        """Whether the scatters are as last sent, by their revisions and
        source files (an Operandi with revisions): then their matrices
        aren't converted and hashed again."""
        scatters = snap.get("scatters") or []
        if not scatters or not all("revision" in sc for sc in scatters):
            self._scatter_revs = None
            return False
        meshes = {m["id"]: m for m in snap.get("meshes") or []}
        try:
            revs = tuple((sc["id"], sc["revision"], self._mesh_file(meshes[sc["source"]])[0]
                          if sc.get("source") in meshes else None, _sig((proxy or {}).get(sc["id"])),
                          _sig(self._link_layer(sc.get("source"))))
                         for sc in scatters)
        except ValueError:
            return False
        if revs == getattr(self, "_scatter_revs", None) and "scatters" in self.sent:
            return True
        self._scatter_revs = revs
        return False

    def _changed(self, name, op):
        s = _sig(op)
        if self.sent.get(name) == s:
            return False
        self.sent[name] = s
        return True

    def _renders(self, m):
        """Whether a mesh renders: shown, unless the scene file's Render
        switch says otherwise (on: renders while hidden, off: never)."""
        if self.plugin is not None:
            r = self.plugin.render_switches().get(m["id"])
            if r is not None:
                return r
        return m.get("visible", True)

    def wants_plugin(self, snap):
        """True when the snapshot's scene has kept LXO records this Sync
        hasn't read (a new scene): ask for them with lxo=True and give them
        to set_plugin()."""
        key = snap.get("lxo_kept")
        return bool(key) and key != self.plugin_key

    def set_plugin(self, lxo, key):
        """The kept records of the scene (snapshot "lxo") for `key` (its
        "lxo_kept" summary). Its kernel becomes the render kernel."""
        self.plugin_key = key
        self.plugin = plugin.PluginScene.from_snapshot({"lxo": lxo}, self.textures)
        for name in [n for n in self.sent if n.startswith(("plugin ", "mat "))]:
            del self.sent[name]
        if self.plugin is not None and self.plugin.kernel():
            self.kernel = self.plugin.kernel()

    def _plugin_ops(self, snap, out):
        """The plug-in's settings (kernel values, camera type, imager, post
        processing, environment, passes, linked node trees), each sent when
        it changed. A remade camera node gets the camera op again."""
        cam = snap.get("camera") or {}
        remade = False
        for op in self.plugin.settings_ops(cam.get("id"), snap.get("lights")):
            if op["op"] == "aovs":
                op = pages.with_passes(op, self.node_values)
            name = "plugin " + op["op"] + " " + str(op.get("node", ""))
            # a new kernel type is a new node: its values go again
            sig = [op, self.kernel] if op.get("node") == "Kernel" else op
            if op["op"] == "droppins" and "plugin pluginnode " + op["node"] not in self.sent:
                continue        # never made
            if op["op"] == "aovs":
                self.aov_values = op["values"] if op.get("on") else {}
            if self._changed(name, sig):
                out.append(op)
                if op["op"] == "droppins":
                    # made again later: everything for that node goes again
                    for k in [k for k in self.sent if k.endswith(" " + op["node"])
                              and k.startswith("plugin ") and k != name]:
                        del self.sent[k]
                else:
                    self.sent.pop("plugin droppins " + str(op.get("node", "")), None)
                remade = remade or (op["op"] == "pluginnode" and op["node"] == "Camera")
        if remade and snap.get("camera"):
            out.append(self._camera_op(snap, snap.get("render", {})))

    def _camera_op(self, snap, render):
        op = ops.camera_op(snap["camera"], render)
        if self.plugin is not None:
            op.update(self.plugin.camera_overrides((snap.get("camera") or {}).get("id")))
            if not op.get("orthographic"):
                op.pop("scale", None)
            # the plug-in's own aperture focuses where Modo's camera does
            # unless its own focus distance is used (soak run 4: without a
            # focal depth Octane's default blurred the whole picture)
            if op.get("aperture") and "focalDepth" not in op:
                op["focalDepth"] = float(snap["camera"].get("focus_distance", 4.0))
                op["autofocus"] = False
        return op

    def collect_view(self, snap):
        """Only the settings and camera ops: while Octane plays a baked
        animation, nothing else may be set over its animators."""
        out = []
        render = snap.get("render", {})
        op = ops.settings_op(render, self.scale, self.max_samples, self._kernel_now(), self.shared_view,
                             self.full_size)
        if self._changed("settings", op):
            out.append(op)
        if snap.get("camera"):
            op = self._camera_op(snap, render)
            if self._changed("camera", op):
                out.append(op)
        self._node_ops(out)
        return out

    def _kernel_now(self):
        """The kernel Octane has: the info channels while a node is solo."""
        if self.solo_tree is not None:
            self.solo_shown = True
            return "info"
        # None leaves Octane's kernel as it is: after solo it is named
        return self.kernel or ("pathtracing" if self.solo_shown else None)

    def _find_solo(self, kit_layers):
        """Reads the solo node's texture; it ends with the node (deleted,
        switched off, another scene)."""
        self.solo_tree = None
        if self.solo is None:
            return
        layer = kit_layers.get(self.solo["node"]) or {}
        if layer.get("kind") == self.solo["kind"]:      # another scene reuses ids
            self.solo_tree = materials.node_tree(self.solo["node"], kit_layers)
        if self.solo_tree is None:
            self.solo = None

    def _shows_solo(self, tag, kid, kit_layers):
        """Whether the material `tag` (its kit layer `kid`) shows the solo
        node: the ones it is wired into, and its own group's (a node that
        isn't wired yet)."""
        if self.solo_tree is None:
            return False
        return tag == self.solo.get("tag") or (kid is not None and (
            str(kid) in self.solo.get("near", ())
            or materials.reaches(kid, self.solo["node"], kit_layers)))

    def _solo_channel(self, out):
        """After every other op on the kernel: the channel solo shows."""
        if self.solo_tree is None:
            self.sent.pop("solo channel", None)
            return
        op = {"op": "nodepins", "node": "Kernel", "pins": {"type": materials.SOLO_CHANNEL}}
        if self._changed("solo channel", [op, self.sent.get("settings"), self.sent.get("nodepins Kernel")]):
            out.append(op)

    def _node_ops(self, out):
        """The settings pages (pages.py) as "nodepins" ops. The kernel's
        and the environment's are sent again whenever their node may have
        been made anew (another kernel type, another environment op)."""
        values = self.node_values
        if self.transparent:
            values = dict(values, kernel=dict(values.get("kernel") or {}, alphaChannel=True))
        changed = pages.changed_nodes(values)
        for page, vals in values.items():
            self.sparse_seen.update(k for k in vals if k in pages.SPARSE)
        for node, op in sorted(pages.node_ops(values, self.sparse_seen).items()):
            if node not in changed and "nodepins " + node not in self.sent:
                continue
            after = {"Kernel": self._kernel_now(), "Environment": self.sent.get("environment"),
                     # the passes op sets the group's pins again
                     "Render AOVs": [self.sent.get("aovs"), self.sent.get("plugin aovs ")]}.get(node)
            if self._changed("nodepins " + node, [op, after]):
                out.append(op)
        self._solo_channel(out)

    def _labels_op(self, snap, items, out):
        """Octane's nodes named after the items (qkLiveBridge's readable
        graph): an object's geometry is "<mesh> (mesh)", a material its
        tag. Cryptomatte mattes (comp_masks.py) are picked by these names."""
        names = {str(m["id"]): m.get("name") or str(m["id"])
                 for m in list(snap.get("meshes") or []) + list(snap.get("lights") or [])}
        self.geometry_keys = {o["id"]: o["key"] for o in items}
        meshes = {}
        for o in items:
            meshes.setdefault(o["key"], names.get(o["id"], o["id"]))
        self.mesh_labels = meshes
        op = {"op": "labels", "readable": True, "ids": names, "meshes": meshes}
        if self._changed("labels", op):
            out.append(op)

    def light_items(self, snap):
        return self._linked_lights(snap)[0]

    def _linked_lights(self, snap):
        """(op, rules, note): the `lights` op for a snapshot, with the plug-in's light
        settings and those in the lights' channels (an animation's frames ask
        it too), and the lights' own linking (light_link.assign)."""
        pl = self.plugin
        sun = plugin.sun_light_id(pl, snap["lights"]) if pl is not None else None
        kept = pl.lights_by_item() if pl is not None else {}
        raw = {str(k) for k, v in kept.items() if plugin.has_light_settings(v)}
        sun = sun or ops.sun_light(snap)
        op = ops.lights_op(snap["lights"], self.textures, sun, raw)
        if pl is not None:
            # the plug-in's light settings over Operandi's
            op["items"] = [e for e in op["items"]
                           if e["id"] not in {str(k) for k in kept}
                           or plugin.apply_light(pl, e, kept[int(e["id"])])]
        lights = {str(l.get("id")): l for l in snap["lights"]}
        for e in op["items"]:
            light = lights.get(e["id"]) or {}
            vals = light_settings.values_of(light, self.light_values.get(e["id"]))
            if vals:
                light_settings.apply(e, light.get("kind"), vals, None if e["id"] in raw else light)
        rules, note = light_link.assign(op["items"], snap["lights"], sun, self.link_rules)
        return op, rules, note

    def _lights_op(self, snap, out):
        if "lights" not in snap:    # an Operandi that doesn't list its lights
            return
        op, self.link_rules, self.link_note = self._linked_lights(snap)
        self.light_entries = op["items"]
        if self._changed("lights", op):
            out.append(op)
            # (a mesh light has no light node, its glowing mesh is an object)
            self.expect["lights"] = [e["id"] for e in op["items"] if e["kind"] != "MESHLIGHT"]

    def collect_moves(self, snap):
        """Only what moved: the camera, the lights and the matrices of the
        meshes Octane has (Send Moves at Once, between full snapshots)."""
        out = self.collect_view(snap)
        self._lights_op(snap, out)
        moved = []
        for mid, _m, _light, world in mesh_lights.places(snap):
            if mid not in self.xforms or not world:
                continue
            matrix = ops.octane_matrix(world)
            if self.xforms[mid] != matrix:
                moved.append({"id": mid, "matrix": matrix})
                self.xforms[mid] = matrix
        if moved:
            out.append({"op": "xform", "items": moved})
        return out

    def collect(self, snap):
        """The ops that bring Octane to `snap`; [] when nothing changed."""
        out = []
        if not self.started:
            out.append({"op": "reset"})
            self.started = True
            self.resets += 1
        kit_layers = snap.get("kit_layers") or {}
        self._find_solo(kit_layers)
        render = snap.get("render", {})
        # the Render item's Transparent Background: Octane's Alpha Channel
        self.transparent = bool(render.get("transparent_film"))
        op = ops.settings_op(render, self.scale, self.max_samples, self._kernel_now(), self.shared_view,
                             self.full_size)
        if self._changed("settings", op):
            out.append(op)
        if snap.get("camera"):
            op = self._camera_op(snap, render)
            if self._changed("camera", op):
                out.append(op)
        pl = self.plugin
        if pl is not None:
            self._plugin_ops(snap, out)
        # materials before objects: a new mesh wires itself to existing pins
        mats = dict(snap.get("materials") or {})
        # tags of meshes the scene file renders while hidden (Operandi lists
        # the materials of shown meshes only)
        for m in snap.get("meshes") or []:
            if self._renders(m) and not m.get("visible", True):
                for t in m.get("tags") or self.mesh_tags.get(m["id"]) or []:
                    mats.setdefault(t, {})
        for tag in self.proxy_tags(snap):
            if tag not in mats and tag in self.loose_materials:
                mats[tag] = self.loose_materials[tag]
        self.proxy_known = set(mats)
        for op in self._pin_materials():
            if self._changed("mat " + op["tag"], op):
                out.append(op)
        for tag, mat in sorted(mats.items()):
            # an Octane material of this kit in the Shader Tree comes first,
            # then the plug-in's records, then Operandi's own material
            kid = mat.get("kit_layer")
            layer = (kit_layers.get(str(kid)) or kit_layers.get(kid)) if kid is not None else None
            layer = materials.surface_layer(mat, layer)
            op = materials.solo_op(tag, self.solo_tree) if self._shows_solo(tag, kid, kit_layers) else None
            if op is None and layer:
                op = materials.material_op(tag, mat, layer, self.textures, kit_layers)
            if op is None and pl is not None:
                op = pl.material_op(tag, ops.pin_name(tag))
            if op is None:
                op = ops.material_op(tag, mat, self.textures)
            if self._changed("mat " + tag, op):
                out.append(op)
        self._lights_op(snap, out)      # before the environment, which has the sun's links
        if pl is None or pl.environment_item() is None:
            env, dome = snap.get("environment"), mesh_lights.radiance(snap.get("lights"))
            self.dome_note = ""
            if dome and not ops.takes_dome(env, self.textures):
                self.dome_note = "a dome light can't be added to an image or the daylight in Octane"
            op = ops.environment_op(env, self.textures, None if self.dome_note else dome)
            sun = next((r for r in self.link_rules if r[0] == 0), None)
            if sun and op["kind"] == "daylight":
                op["sunShadowsExclude"] = light_link.shadow_set(sun)
            if self._changed("environment", op):
                out.append(op)
            op = ops.visible_environment_op(env, None if self.dome_note else dome)
            # nothing to drop when none was ever made
            if (op["op"] != "droppins" or "visible environment" in self.sent) \
                    and self._changed("visible environment", op):
                out.append(op)
        self._node_ops(out)
        if "outputs" in snap and (pl is None or pl.render_item() is None):
            # Render Outputs -> Octane render passes
            op = pages.with_passes(ops.aovs_op(snap["outputs"]), self.node_values)
            self.aov_values = op["values"]
            if self._changed("aovs", op):
                out.append(op)

        items = []
        placed = []             # what an ORBX stands in for (id, its mesh, proxy)
        vis = {}
        mesh_plugin = pl.mesh_settings() if pl is not None else {}
        # Octane tells objects apart by their object layer: with an object
        # ID pass every mesh gets one (soak run 12: one colour for all)
        ids = _object_id_passes(self.aov_values)
        entries = {e["id"]: e for e in self.light_entries}
        for mid, m, light, world in mesh_lights.places(snap):
            keyed = mid in self.keyed_vis and light is None
            if not (self._renders(m) or keyed or light):
                continue
            key, rel = self._mesh_file(m)
            if key is None or not world:
                continue
            item = {"id": mid, "key": key, "file": rel, "matrix": ops.octane_matrix(world), "subd": 0}
            if rel.endswith(".pts"):
                # points only: the service copies the rest from the mesh
                # it had (base), or reads the OBJ of the shape (obj)
                item.update(self.deform[str(m["id"])])
            if light:
                lid = str(light["id"])
                item.update(key=key + mesh_lights.SUFFIX + lid, emitter=lid, layer=entries.get(lid, {}).get("layer"))
                if entries.get(lid, {}).get("shadowSet"):
                    item["shadowSet"] = entries[lid]["shadowSet"]
                items.append(item)
                continue
            layer = ops.object_layer(m.get("render"))
            extra = mesh_plugin.get(m["id"])
            if extra:
                item["subd"] = extra.get("subd", 0)
                if extra.get("layer"):
                    layer = dict(layer or {}, **extra["layer"])
            owner, proxy = self._proxy_of(m, extra)
            if proxy:
                item["proxy"] = proxy
                placed.append((mid, owner, proxy))
            links = self._link_layer(m["id"])
            if links:
                layer = dict(layer or {}, **links)
            if layer or ids:
                # (a value, so the layer is no empty JSON object)
                item["layer"] = layer or {"layerId": 1}
            if keyed:
                item["vis"] = vis[mid] = bool(m.get("visible", True))
            items.append(item)
        self.proxy_shapes = {}
        for m in snap.get("meshes") or []:
            if m.get("name") in self._geometry_names():
                try:
                    key, rel = self._mesh_file(m)
                except ValueError:
                    continue        # its shape comes with the next snapshot
                if key is not None and not rel.endswith(".pts"):
                    self.proxy_shapes.setdefault(m["name"], (key, rel))
        scatter_proxy = self._scatter_proxies(snap, mesh_plugin, placed)
        self._place_proxies(placed)
        self._labels_op(snap, items, out)
        shape_sig = _sig([(o["id"], o["key"], o.get("layer"), o["subd"], "vis" in o, o.get("proxy"), o.get("shadowSet"))
                          for o in items])
        if shape_sig != self.objects:
            self.objects = shape_sig
            out.append({"op": "objects", "items": items})
            self.xforms = {o["id"]: o["matrix"] for o in items}
            self.vis = vis
            self.expect["objects"] = [{"id": o["id"], "key": o["key"]} for o in items]
        else:
            flipped = [{"kind": "obj", "id": k, "on": v} for k, v in sorted(vis.items())
                       if self.vis.get(k) != v]
            if flipped:
                out.append({"op": "visibility", "items": flipped})
                self.vis = vis
            moved = [{"id": o["id"], "matrix": o["matrix"]} for o in items
                     if self.xforms.get(o["id"]) != o["matrix"]]
            if moved:
                out.append({"op": "xform", "items": moved})
                for o in moved:
                    self.xforms[o["id"]] = o["matrix"]
        if "scatters" in snap and not self._scatters_same(snap, scatter_proxy):
            meshes = {m["id"]: m for m in snap.get("meshes") or []}
            scatters = []
            for sc in snap["scatters"]:
                src = meshes.get(sc.get("source"))
                if src is None:
                    continue
                key, rel = self._mesh_file(src)
                if key is None:
                    continue
                scatters.append({"id": sc["id"], "key": key, "file": rel, "subd": 0,
                                 "matrices": [ops.octane_matrix(r) for r in sc["matrices"]]})
                if sc["id"] in scatter_proxy:
                    scatters[-1]["proxy"] = scatter_proxy[sc["id"]]
                links = self._link_layer(sc["source"])
                if links:
                    scatters[-1]["layer"] = links
            op = {"op": "scatters", "items": scatters}
            if self._changed("scatters", op):
                out.append(op)
                self.expect["scatters"] = [{"id": x["id"], "count": len(x["matrices"])}
                                           for x in scatters]
        out += self.proxy_ops(collected=True) or []
        return out

    def _proxy_of(self, mesh, extra):
        """(the mesh that says so, the proxy for the objects op) of a mesh
        rendered as an ORBX; (None, None) without one. An instance has its
        source's, unless it has one of its own."""
        base = (extra or {}).get("proxy")       # a scene of the plug-in's: delay, speed
        for owner in (mesh.get("id"), mesh.get("instance_of")):
            kept = self.proxies.get(str(owner)) if owner is not None else None
            if not kept or (kept.get("bare") and str(owner) == str(mesh.get("id"))
                            and str(mesh.get("instance_of")) in self.proxies):
                continue
            try:
                mtime = int(os.path.getmtime(kept["file"]))
            except OSError:
                continue            # the file isn't there: the mesh itself
            return str(owner), dict(base or {}, file=kept["file"], mtime=mtime)
        return (str(mesh.get("id")), dict(base)) if base else (None, None)

    def _scatter_proxies(self, snap, mesh_plugin, placed):
        """{scatter id: proxy} for the copies of a mesh with an ORBX."""
        meshes = {m["id"]: m for m in snap.get("meshes") or []}
        out = {}
        for sc in snap.get("scatters") or []:
            src = meshes.get(sc.get("source"))
            owner, proxy = self._proxy_of(src, mesh_plugin.get(src["id"])) if src else (None, None)
            if proxy:
                out[sc["id"]] = proxy
                placed.append(("scatter %s" % sc["id"], owner, proxy))
        return out

    def _geometry_names(self):
        return {w["geometry"] for p in self.proxies.values() for w in p["inputs"] if w.get("geometry")}

    def proxy_tags(self, snap=None):
        """The materials the inputs need: those they name and those of the
        meshes on a Geometry In."""
        out = proxies.tags(self.proxies)
        names = self._geometry_names()
        for m in (snap or {}).get("meshes") or [] if names else []:
            if m.get("name") in names:
                out |= set(m.get("tags") or self.mesh_tags.get(m["id"]) or [])
        return out

    def _pin_materials(self):
        """Material ops for the trees the plug-in linked into the material
        pins of its proxies (Add Material Pins)."""
        if self.plugin is None:
            return []
        out = {}
        for entry in self.plugin.mesh_settings().values():
            for pin in (entry.get("pins") or {}).values():
                out[pin["sig"]] = {"op": "material", "tag": "proxy-pin-" + pin["sig"], "kind": "tree",
                                   "tree": pin["tree"], "sig": pin["sig"]}
        return [out[k] for k in sorted(out)]

    def _inputs_of(self, owner):
        """What the mesh `owner` wants on its ORBX's inputs: the plug-in's
        material pins, and over them what is set in Operandi."""
        inputs = list((self.proxies.get(owner) or {}).get("inputs") or [])
        if self.plugin is not None and str(owner).isdigit():
            pins = (self.plugin.mesh_settings().get(int(owner)) or {}).get("pins") or {}
            have = {w["name"] for w in inputs}
            inputs += [{"name": n, "tag": "proxy-pin-" + p["sig"]} for n, p in sorted(pins.items()) if n not in have]
        return inputs

    def _for_octane(self, inputs, missing):
        """The inputs with Octane's names for materials and meshes. One that
        names something that isn't there is left out: the file's own stays."""
        out = []
        for w in inputs:
            if "lost" in w:
                missing.add(w["lost"])
                continue
            if "tag" in w:
                w = {"name": w["name"], "material": w["tag"]}
            elif w.get("material") or w.get("of"):
                tag = w.get("material") or w.get("of")
                if tag not in self.proxy_known:
                    missing.add("material " + tag)
                    continue
                w = dict(w, **{"material" if w.get("material") else "of": ops.pin_name(tag)})
            elif "geometry" in w:
                if w["geometry"] not in self.proxy_shapes:
                    missing.add("mesh " + w["geometry"])
                    continue
                key, rel = self.proxy_shapes[w["geometry"]]
                w = {"name": w["name"], "geometry": {"key": key, "file": rel}}
            elif "image" in w:
                found = self.textures.find(w["image"]) if self.textures else w["image"]
                if not found:
                    missing.add("image " + w["image"])
                    continue
                w = dict(w, image=found)
            out.append(w)
        return out

    def _assign(self, placed):
        """{object id: variant} by the values its proxy has now."""
        users = {}
        for oid, owner, proxy in placed:
            kept = self.proxies.get(owner) or {}
            key = json.dumps({k: v for k, v in proxy.items() if k != "variant"}, sort_keys=True)
            # an object that moves shares with the instances and copies of
            # its own mesh only
            users[oid] = (key, self._inputs_of(owner), owner if kept.get("moving") else "")
        return self.proxy_variants.assign(users)

    def _place_proxies(self, placed):
        variants = self._assign(placed)
        for oid, _owner, proxy in placed:
            if variants[oid]:
                proxy["variant"] = variants[oid]
        self.proxy_users = placed

    def proxy_ops(self, collected=False):
        """The op that brings the proxies' inputs to `proxies`, [] when they
        are; None when an object needs another copy of its file first (the
        next collect() places it)."""
        placed = self.proxy_users
        if any((self.proxies.get(owner) or {}).get("file") not in (None, proxy["file"])
               for _oid, owner, proxy in placed):
            return None             # another file, not placed yet: its values aren't the old one's
        before = dict(self.proxy_variants.last)
        variants = self._assign(placed)
        if any(variants[oid] != proxy.get("variant", 0) for oid, _owner, proxy in placed):
            self.proxy_variants.last = before
            return None
        if not collected and (
                any(t not in self.proxy_known and t in self.loose_materials for t in proxies.tags(self.proxies))
                or self._geometry_names() - set(self.proxy_shapes)):
            self.proxy_variants.last = before
            return None             # a material or mesh Octane hasn't got yet
        op = self.proxy_op_now()
        if not op["items"] and "proxyinputs" not in self.sent:
            return []
        return [op] if self._changed("proxyinputs", op) else []

    def proxy_op_now(self):
        """The proxyinputs op for `proxies` as placed."""
        missing = set()
        op = proxies.inputs_op([(proxy, self._for_octane(self._inputs_of(owner), missing))
                                for _oid, owner, proxy in self.proxy_users])
        self.proxy_note = "ORBX inputs: no " + ", ".join(sorted(missing)) if missing else ""
        return op

    def set_keyed_vis(self, ids):
        """The meshes whose visibility the animation keys (timeline.sample's
        anim["visibility"]["obj"]); the next collect gives them switches."""
        self.keyed_vis = {str(i) for i in ids}

    def push(self, snap):
        """Collects and sends one batch. Returns the batch's gen, or None when
        nothing changed."""
        return self.exchange.send(self.collect(snap))

    def forget(self):
        """After the service restarted (another Octane project): send all again."""
        keyed, kernel, values = self.keyed_vis, self.kernel, self.node_values
        pl, key, lights, links = self.plugin, self.plugin_key, self.light_values, self.link_masks
        proxied, loose, resets = self.proxies, self.loose_materials, self.resets
        shared, solo, shown, full = self.shared_view, self.solo, self.solo_shown, self.full_size
        self.__init__(self.exchange, self.scale, self.max_samples)
        self.shared_view, self.solo, self.solo_shown, self.full_size = shared, solo, shown, full
        self.keyed_vis, self.kernel, self.node_values = keyed, kernel, values
        self.plugin, self.plugin_key, self.light_values, self.link_masks = pl, key, lights, links
        self.proxies, self.loose_materials, self.resets = proxied, loose, resets


def _object_id_passes(values):
    """Whether the render passes `values` tell objects apart (object ID,
    the instance and object cryptomattes)."""
    return any(v and k.startswith(("renderPassObjectId", "renderPassCryptomatteObject",
                                   "renderPassCryptomatteInstance"))
               for k, v in (values or {}).items())
