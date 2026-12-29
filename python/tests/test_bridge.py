# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""python3 -m unittest discover -s tests (from the kit's python/ folder)."""
import json
import math
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from octane_bridge import Exchange, Sync, objfile, ops  # noqa: E402

IDENT = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]


def moved(x):
    return [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [x, 0, 0, 1]]


QUAD = {"points": [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)], "polygons": [[0, 1, 2, 3]]}


def snapshot(meshes, camera_z=5.0):
    return {
        "render": {"width": 1920, "height": 1080},
        "camera": {"world": [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, camera_z, 1]],
                   "focal_length": 0.05, "aperture": [0.036, 0.024], "focus_distance": 5.0},
        "materials": {"Red Paint": {"albedo": [1, 0, 0], "roughness": 0.3}},
        "meshes": meshes,
    }


class ObjTests(unittest.TestCase):
    def test_layout_and_material_groups(self):
        mesh = dict(QUAD, polygons=[[0, 1, 2], [0, 2, 3]], tags=["Red Paint", "Glass"],
                    uvs=[(0, 0), (1, 0), (1, 1), (0, 0), (1, 1), (0, 1)])
        text, order = objfile.to_obj(mesh)
        self.assertEqual(order, ["Red Paint", "Glass"])
        self.assertIn("usemtl Red_Paint\nf 1/1 2/2 3/3\nusemtl Glass\nf 1/1 3/3 4/4", text)
        self.assertEqual(text.count("\nvt "), 4)    # shared corners share a vt

    def test_same_shape_same_key(self):
        a, _ = objfile.to_obj(QUAD)
        b, _ = objfile.to_obj(dict(QUAD))
        self.assertEqual(objfile.content_key(a), objfile.content_key(b))

    def test_wrong_corner_count_is_an_error(self):
        with self.assertRaises(ValueError):
            objfile.to_obj(dict(QUAD, uvs=[(0, 0)]))


class OpsTests(unittest.TestCase):
    def test_matrix_transposed(self):
        self.assertEqual(ops.octane_matrix(moved(2))[0], [1, 0, 0, 2])

    def test_fov_horizontal_fill(self):
        fov = ops.horizontal_fov(0.05, 0.036, 0.024, "fill", 1920, 1080)
        self.assertAlmostEqual(fov, math.degrees(2 * math.atan(0.018 / 0.05)), places=6)

    def test_camera_looks_down_minus_z(self):
        op = ops.camera_op(snapshot([])["camera"], {"width": 100, "height": 100})
        self.assertEqual(op["target"], [0, 0, 0])
        self.assertEqual(op["aperture"], 0.0)

    def test_missing_texture_left_out(self):
        op = ops.material_op("a", {"albedo_osl": "shader OperandiTexture() {}",
                                   "albedo": [1, 0, 0]})
        self.assertEqual(op["albedoOsl"], "shader OperandiTexture() {}")
        self.assertNotIn("roughnessOsl", op)
        op = ops.material_op("a", {"albedo_tex": "/nowhere/x.png"})
        self.assertNotIn("albedoTex", op)

    def test_preview_resolution_fit(self):
        self.assertEqual(ops.resolution({"width": 4000, "height": 2000}, -1000), [1000, 500])


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ex = Exchange(self.tmp.name)
        self.sync = Sync(self.ex)

    def tearDown(self):
        self.tmp.cleanup()

    def names(self, batch):
        return [o["op"] for o in batch]

    def test_first_batch_sends_everything(self):
        batch = self.sync.collect(snapshot([dict(QUAD, id=1, world=IDENT)]))
        self.assertEqual(self.names(batch),
                         ["reset", "settings", "camera", "material", "environment", "labels", "objects"])
        obj = batch[-1]["items"][0]
        self.assertTrue(os.path.isfile(os.path.join(self.tmp.name, obj["file"])))

    def test_nothing_changed_nothing_sent(self):
        s = snapshot([dict(QUAD, id=1, world=IDENT)])
        self.sync.collect(s)
        self.assertEqual(self.sync.collect(s), [])

    def test_move_sends_only_xform(self):
        self.sync.collect(snapshot([dict(QUAD, id=1, world=IDENT)]))
        batch = self.sync.collect(snapshot([dict(QUAD, id=1, world=moved(3))]))
        self.assertEqual(self.names(batch), ["xform"])
        self.assertEqual(batch[0]["items"][0]["matrix"][0][3], 3)

    def test_a_deforming_mesh_sends_only_its_points(self):
        import struct
        self.sync.collect(snapshot([dict(QUAD, id=1, world=IDENT)]))
        bent = [list(p) for p in QUAD["points"]]
        bent[0][2] += 0.5
        batch = self.sync.collect(snapshot([dict(QUAD, id=1, world=IDENT, points=bent)]))
        item = next(op for op in batch if op["op"] == "objects")["items"][0]
        self.assertTrue(item["file"].endswith(".pts"))
        self.assertTrue(item["obj"].endswith(".obj") and item["base"] and item["count"] == len(bent))
        with open(os.path.join(self.ex.root, item["file"]), "rb") as f:
            data = f.read()
        self.assertEqual(len(data), 12 * len(bent))
        self.assertAlmostEqual(struct.unpack_from("<3f", data, 0)[2], bent[0][2], places=5)
        # back to the first shape: the OBJ again; new polygons: a new OBJ
        batch = self.sync.collect(snapshot([dict(QUAD, id=1, world=IDENT)]))
        item = next(op for op in batch if op["op"] == "objects")["items"][0]
        self.assertTrue(item["file"].endswith(".obj"))
        self.assertNotIn("base", item)

    def test_points_after_an_undo_keep_their_own_polygons(self):
        # funk, 2026-12-18: a sphere split in two rendered with broken
        # shading until Sync. An undo gave the mesh an earlier shape's file
        # (by its revision), but the points path still took the later
        # shape's polygons and the undone file as its base: Octane got the
        # other shape's polygons with these points.
        two = {"points": QUAD["points"] + [(2, 0, 0), (2, 1, 0)],
               "polygons": [[0, 1, 2, 3], [1, 4, 5, 2]]}
        self.sync.collect(snapshot([dict(two, id=1, world=IDENT, revision="r1")]))
        whole = self.sync.mesh_keys[1][1]
        self.sync.collect(snapshot([dict(QUAD, id=1, world=IDENT, revision="r2")]))
        # undo: the whole shape again, by its revision (no geometry asked for)
        self.sync.collect(snapshot([{"id": 1, "world": IDENT, "revision": "r1"}]))
        self.assertEqual(self.sync.mesh_keys[1][1], whole)
        bent = [list(p) for p in QUAD["points"]]
        bent[0][2] += 0.5
        batch = self.sync.collect(snapshot([dict(QUAD, id=1, world=IDENT, points=bent, revision="r3")]))
        item = next(op for op in batch if op["op"] == "objects")["items"][0]
        self.assertNotEqual(item.get("base"), whole)
        self.assertTrue(item["file"].endswith(".obj"))

    def test_camera_only(self):
        self.sync.collect(snapshot([dict(QUAD, id=1, world=IDENT)]))
        self.assertEqual(self.names(self.sync.collect(snapshot([dict(QUAD, id=1, world=IDENT)], 7.0))), ["camera"])

    def test_instances_share_one_file(self):
        batch = self.sync.collect(snapshot([dict(QUAD, id=1, world=IDENT), dict(QUAD, id=2, world=moved(2))]))
        items = batch[-1]["items"]
        self.assertEqual(items[0]["file"], items[1]["file"])
        self.assertEqual(len(os.listdir(self.ex.meshes)), 1)

    def test_hidden_and_removed_objects_drop_from_list(self):
        self.sync.collect(snapshot([dict(QUAD, id=1, world=IDENT), dict(QUAD, id=2, world=IDENT)]))
        batch = self.sync.collect(snapshot([dict(QUAD, id=1, world=IDENT, visible=False)]))
        self.assertEqual([op for op in batch if op["op"] != "labels"], [{"op": "objects", "items": []}])

    def test_octane_names_nodes_after_the_items(self):
        batch = self.sync.collect(snapshot([dict(QUAD, id=1, name="Teapot", world=IDENT),
                                            dict(QUAD, id=2, name="Copy", world=moved(2))]))
        labels = next(op for op in batch if op["op"] == "labels")
        self.assertTrue(labels["readable"])
        self.assertEqual(labels["ids"]["1"], "Teapot")
        key = self.sync.geometry_keys["1"]
        self.assertEqual(self.sync.geometry_keys["2"], key)          # one geometry for both
        self.assertEqual(labels["meshes"], {key: "Teapot"})
        again = self.sync.collect(snapshot([dict(QUAD, id=1, name="Teapot", world=IDENT),
                                            dict(QUAD, id=2, name="Copy", world=moved(2))]))
        self.assertNotIn("labels", self.names(again))

    def test_an_instance_needs_no_geometry_of_its_own(self):
        self.sync.collect(snapshot([dict(QUAD, id=1, world=IDENT, revision="r1")]))
        later = snapshot([{"id": 1, "world": IDENT, "revision": "r1"},
                          {"id": 2, "world": moved(2), "revision": "r1", "instance_of": 1}])
        self.assertEqual(self.sync.needs_geometry(later), [])
        items = self.sync.collect(later)[-1]["items"]
        self.assertEqual(items[0]["key"], items[1]["key"])

    def test_a_replicator_is_one_scatter(self):
        proto = dict(QUAD, id=1, world=IDENT, visible=False, revision="p")
        s = snapshot([proto])
        s["scatters"] = [{"id": "5|1", "source": 1, "matrices": [moved(1), moved(2), moved(3)]}]
        self.assertEqual(self.sync.needs_geometry(dict(s, meshes=[{"id": 1, "visible": False,
                                                                  "revision": "p"}])), [1],
                         "a hidden prototype's geometry is asked for")
        batch = self.sync.collect(s)
        sc = [o for o in batch if o["op"] == "scatters"][0]["items"][0]
        self.assertEqual(sc["id"], "5|1")
        self.assertEqual(len(sc["matrices"]), 3)
        self.assertEqual(sc["matrices"][2][0][3], 3)
        objects = [o for o in batch if o["op"] == "objects"][0]
        self.assertEqual(objects["items"], [], "the hidden prototype isn't placed itself")
        self.assertEqual(self.sync.collect(s), [])

    def test_an_object_id_pass_gives_every_mesh_an_object_layer(self):
        # soak run 12: without object layers Octane's object ID pass had one
        # colour for all objects
        s = snapshot([dict(QUAD, id=1, world=IDENT), dict(QUAD, id=2, world=moved(2))])
        objs = [o for o in self.sync.collect(s) if o["op"] == "objects"][0]
        self.assertNotIn("layer", objs["items"][0])
        s["outputs"] = [{"effect": "Segment ID"}]
        objs = [o for o in self.sync.collect(s) if o["op"] == "objects"][0]
        self.assertEqual([o["layer"] for o in objs["items"]], [{"layerId": 1}, {"layerId": 1}])

    def test_render_flags_become_an_object_layer(self):
        m = dict(QUAD, id=1, world=IDENT, render={"camera": False, "shadows": True})
        item = self.sync.collect(snapshot([m]))[-1]["items"][0]
        self.assertEqual(item["layer"], {"camera_visibility": False})
        m2 = dict(m, render={"camera": True, "shadows": True})
        batch = self.sync.collect(snapshot([m2]))
        self.assertEqual(self.names(batch), ["objects"], "a layer change places it again")
        self.assertNotIn("layer", batch[0]["items"][0])

    def test_batch_file_and_ack(self):
        gen = self.sync.push(snapshot([]))
        with open(os.path.join(self.ex.inbox, "%012d.json" % gen)) as f:
            self.assertEqual(json.load(f)["gen"], gen)
        self.assertFalse(self.ex.acknowledged())
        with open(os.path.join(self.ex.out, "status.json"), "w") as f:
            json.dump({"gen": gen}, f)
        self.assertTrue(self.ex.acknowledged())
        self.assertFalse(self.ex.service_alive())


ROWS = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [1, 2, 3, 1]]


class LightTests(unittest.TestCase):
    def test_area_light_turns_to_face_like_octane(self):
        e = ops.light_entry({"id": 4, "kind": "area", "world": ROWS, "intensity": 3.0,
                             "width": 2.0, "height": 1.0, "color": [1, 0.5, 0.5]})
        self.assertEqual(e["kind"], "QUAD")
        self.assertEqual(e["size"], [2.0, 1.0])
        self.assertEqual(e["matrix"][2][:3], [0, 0, -1], "Z turned round")
        self.assertEqual([r[3] for r in e["matrix"]], [1, 2, 3])
        self.assertEqual(e["emission"]["power"], 3.0)
        self.assertEqual(e["color"], [1.0, 0.5, 0.5])

    def test_sun_points_its_x_at_the_sun(self):
        e = ops.light_entry({"id": 1, "kind": "directional", "world": ROWS, "spread_angle": 2.0})
        self.assertEqual(e["kind"], "DIRLIGHT")
        self.assertEqual(e["sundir"], [0, 0, 1], "Operandi's back, toward the sun")
        self.assertEqual(e["pins"]["dirAnalyticLightAngle"], 2.0)

    def test_spot_cone(self):
        e = ops.light_entry({"id": 2, "kind": "spot", "world": ROWS, "cone_angle": 90.0,
                             "soft_edge": 9.0})
        self.assertEqual(e["kind"], "VOLSPOT")
        self.assertAlmostEqual(e["spot"]["coneWidth"], 1.0)
        self.assertAlmostEqual(e["spot"]["hardness"], 0.8)

    def test_mesh_and_dome_are_skipped_and_the_list_is_full(self):
        op = ops.lights_op([{"id": 9, "kind": "mesh", "world": ROWS},
                            {"id": 3, "kind": "point", "world": ROWS, "radius": 0.0}])
        self.assertEqual([i["id"] for i in op["items"]], ["3"])
        self.assertEqual(op["items"][0]["radius"], 0.005)


class EnvironmentTests(unittest.TestCase):
    def test_constant_and_gradient_are_one_colour(self):
        op = ops.environment_op({"kind": "constant", "zenith": [0.2, 0.3, 0.4], "intensity": 2.0})
        self.assertEqual(op, {"op": "environment", "kind": "color",
                              "color": [0.2, 0.3, 0.4], "power": 2.0})
        op = ops.environment_op({"kind": "four_color", "zenith": [1, 1, 1], "sky": [0, 0, 0],
                                 "ground": [1, 1, 1], "nadir": [0, 0, 0], "intensity": 1.0})
        self.assertEqual(op["color"], [0.5, 0.5, 0.5])

    def test_physical_daylight_takes_the_sun(self):
        op = ops.environment_op({"kind": "physical", "sun": [0, 1, 0], "haze": 3.0,
                                 "intensity": 1.0})
        self.assertEqual(op["kind"], "daylight")
        self.assertEqual(op["sundir"], [0.0, 1.0, 0.0])
        self.assertEqual(op["turbidity"], 3.0)

    def test_nothing_is_daylight(self):
        self.assertEqual(ops.environment_op(None), {"op": "environment", "kind": "daylight"})


class PassTests(unittest.TestCase):
    def test_render_outputs_become_octane_passes(self):
        op = ops.aovs_op([{"effect": "Final Color"}, {"effect": "Depth", "max_depth": 20.0},
                          {"effect": "Cryptomatte", "cryptomatte": "Material"},
                          {"effect": "Dpdu"}])
        self.assertTrue(op["on"])
        self.assertEqual(op["values"], {"renderPassZDepth": True, "Z_depth_max": 20.0,
                                        "renderPassCryptomatteMaterialNodeName": True})
        self.assertEqual(ops.unmapped_outputs([{"effect": "Dpdu"}, {"effect": "Alpha"}]), ["Dpdu"])

    def test_only_final_color_turns_the_passes_off(self):
        self.assertEqual(ops.aovs_op([{"effect": "Final Color"}]),
                         {"op": "aovs", "on": False, "values": {}})

    def test_sync_sends_passes_when_they_change(self):
        tmp = tempfile.TemporaryDirectory()
        try:
            sync = Sync(Exchange(tmp.name))
            s = snapshot([])
            s["outputs"] = [{"effect": "Final Color"}]
            self.assertIn("aovs", [o["op"] for o in sync.collect(s)])
            self.assertEqual(sync.collect(s), [])
            s["outputs"].append({"effect": "Depth"})
            self.assertEqual([o["op"] for o in sync.collect(s)], ["aovs"])
        finally:
            tmp.cleanup()

    def test_show_pass_picks_by_name_and_steps(self):
        import octane_bridge as kit
        from octane_bridge import Live
        tmp = tempfile.TemporaryDirectory()
        try:
            kit._live = Live(None, Exchange(tmp.name))
            ex = kit._live.exchange
            with open(os.path.join(ex.out, "aovs.json"), "w") as f:
                json.dump({"passes": [{"id": 0, "name": "Beauty"}, {"id": 1003, "name": "Z-depth"}],
                           "display": 0}, f)
            kit.showPass("next")
            kit.showPass("z-depth")
            kit.showPass("beauty")
            sent = []
            for name in sorted(os.listdir(ex.inbox)):
                with open(os.path.join(ex.inbox, name)) as f:
                    sent += json.load(f)["ops"]
            self.assertEqual([o["id"] for o in sent], [1003, 1003, 0])
        finally:
            kit._live = None
            tmp.cleanup()

    def test_colour_sends_ocio_and_lut(self):
        import octane_bridge as kit
        from octane_bridge import Live
        tmp = tempfile.TemporaryDirectory()
        try:
            kit._live = Live(None, Exchange(tmp.name))
            kit.color(view="ACES: sRGB", look="", lut="")
            ex = kit._live.exchange
            name = sorted(os.listdir(ex.inbox))[-1]
            with open(os.path.join(ex.inbox, name)) as f:
                sent = json.load(f)["ops"]
            self.assertEqual(sent[0], {"op": "ocio", "view": "ACES: sRGB", "look": ""})
            self.assertEqual(sent[1]["op"], "lut")
            self.assertEqual(sent[1]["file"], "")
        finally:
            kit._live = None
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
