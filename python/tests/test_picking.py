# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""The render view's pickers: kept shapes, a ray in each mesh's space, the
search off Operandi's turn."""
import os
import random
import sys
import tempfile
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from octane_bridge import picking, viewtools  # noqa: E402
from test_viewtools import CAM, QUAD  # noqa: E402

RES = {"width": 1920, "height": 1080}


def grid(n, z=0.0, tag="Grid"):
    """An n x n grid of quads over -1..1, at height z."""
    pts = [(-1 + 2.0 * i / n, -1 + 2.0 * j / n, z) for j in range(n + 1) for i in range(n + 1)]
    polys = [[j * (n + 1) + i, j * (n + 1) + i + 1, (j + 1) * (n + 1) + i + 1, (j + 1) * (n + 1) + i]
             for j in range(n) for i in range(n)]
    return pts, polys, [tag] * len(polys)


class PickerTest(unittest.TestCase):
    def test_it_agrees_with_the_world_space_pick(self):
        rnd = random.Random(4)
        pts, polys, tags = grid(30)
        mesh = {"id": "g", "name": "Grid", "revision": 7, "visible": True,
                # turned, scaled and moved
                "world": [[0, 2, 0, 0], [-2, 0, 0, 0], [0, 0, 1, 0], [0.3, -0.2, 1.5, 1]],
                "points": pts, "polygons": polys, "tags": tags}
        p = picking.Picker()
        p.keep({"meshes": [mesh]})
        bare = {k: v for k, v in mesh.items() if k not in ("points", "polygons", "tags")}
        for _ in range(40):
            o, d = viewtools.camera_ray(CAM, RES, rnd.random(), rnd.random())
            want = viewtools.pick([mesh], o, d)
            got = p.pick([bare], o, d)
            if want is None:
                self.assertIsNone(got)
            else:
                self.assertEqual(got["id"], "g")
                self.assertAlmostEqual(got["depth"], want["depth"], places=6)

    def test_an_instance_shares_its_source_shape(self):
        p = picking.Picker()
        src = dict(QUAD, revision=3)
        p.keep({"meshes": [src]})
        inst = {"id": "i", "name": "Copy", "revision": 3, "visible": True,
                "world": [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 2, 1]]}
        o, d = viewtools.camera_ray(CAM, RES, 0.5, 0.5)
        hit = p.pick([{"id": "q", "revision": 3, "world": QUAD["world"]}, inst], o, d)
        self.assertEqual((hit["id"], hit["tag"]), ("i", "Red"))
        self.assertAlmostEqual(hit["depth"], 3.0, places=5)

    def test_shapes_no_mesh_uses_go(self):
        p = picking.Picker()
        p.keep({"meshes": [dict(QUAD, revision=1)]})
        self.assertEqual(p.missing([dict(QUAD, revision=1)]), [])
        p.keep({"meshes": [{"id": "q", "revision": 2, "world": QUAD["world"]}]})
        self.assertEqual(p.missing([{"id": "q", "revision": 2, "world": QUAD["world"]}]), ["q"])
        self.assertEqual(p.shapes, {})
        self.assertEqual(p.raw, {})


class PickCommandTest(unittest.TestCase):
    def setUp(self):
        self.ran, self.posted = [], []
        fake = types.ModuleType("operandi")
        fake.CommandError = type("CommandError", (Exception,), {})
        fake.run = lambda name, **kw: self.ran.append((name, kw))
        fake.post = lambda fn, label="Kit", kit=None: self.posted.append(fn)
        self._old = sys.modules.get("operandi")
        sys.modules["operandi"] = fake
        import octane_bridge as kit
        from octane_bridge import Exchange, Live
        self.kit = kit
        self.tmp = tempfile.TemporaryDirectory()
        test = self

        class Scene:
            def __init__(self):
                self.geometry_asked = []

            def snapshot(self, geometry=None, time=None, lxo=False):
                if geometry is not None:
                    self.geometry_asked.append(list(geometry))
                    return {"meshes": [dict(QUAD, revision=1)]}
                bare = {k: v for k, v in QUAD.items() if k not in ("points", "polygons", "tags")}
                return {"camera": CAM, "render": RES, "meshes": [dict(bare, revision=1)]}
        self.scene = Scene()
        kit._live = Live(self.scene, Exchange(self.tmp.name), follow=False)
        test.link = kit._live

    def tearDown(self):
        self.kit._live = None
        if self._old is None:
            sys.modules.pop("operandi", None)
        else:
            sys.modules["operandi"] = self._old
        self.tmp.cleanup()

    def wait_posted(self):
        import time
        for _ in range(200):
            if self.posted:
                return self.posted.pop(0)
            time.sleep(0.01)
        self.fail("the pick never answered")

    def test_a_pick_answers_on_operandis_turn(self):
        self.kit.pick("object", 0.5, 0.5)
        self.assertEqual(self.ran, [])          # nothing selected on the click's turn
        self.wait_posted()()
        self.assertEqual(self.ran, [("select.item", {"item": "q"})])
        # the shape is kept: a second click asks for no geometry
        self.kit.pick("object", 0.5, 0.5)
        self.wait_posted()()
        self.assertEqual(self.scene.geometry_asked, [["q"]])


if __name__ == "__main__":
    unittest.main()
