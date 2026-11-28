# SPDX-License-Identifier: MIT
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
        self.assertEqual(self.names(batch), ["reset", "settings", "camera", "material", "environment", "objects"])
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
        self.assertEqual(batch, [{"op": "objects", "items": []}])

    def test_batch_file_and_ack(self):
        gen = self.sync.push(snapshot([]))
        with open(os.path.join(self.ex.inbox, "%012d.json" % gen)) as f:
            self.assertEqual(json.load(f)["gen"], gen)
        self.assertFalse(self.ex.acknowledged())
        with open(os.path.join(self.ex.out, "status.json"), "w") as f:
            json.dump({"gen": gen}, f)
        self.assertTrue(self.ex.acknowledged())
        self.assertFalse(self.ex.service_alive())


if __name__ == "__main__":
    unittest.main()
