# SPDX-License-Identifier: MIT
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from octane_bridge import Exchange, Live  # noqa: E402

IDENT = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]
CAM = {"world": [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 5, 1]], "fov": 40.0,
       "projection": "perspective", "lens_shift": [0, 0], "focus_distance": 5.0,
       "dof": True, "aperture_radius": 0.01}


class FakeScene:
    """operandi.scene_snapshot as the core query answers it."""

    def __init__(self):
        self.revision = "a"
        self.asked = []

    def snapshot(self, geometry=None):
        m = {"id": 7, "name": "Cube", "visible": True, "world": IDENT, "revision": self.revision}
        if geometry is not None:
            self.asked.append(list(geometry))
            z = 0.0 if self.revision == "a" else 1.0
            m.update(points=[(0, 0, z), (1, 0, z), (0, 1, z)], polygons=[[0, 1, 2]], tags=["Default"],
                     normals=[(0, 0, 1)] * 3)
        return {"render": {"width": 640, "height": 480}, "camera": CAM, "materials": {},
                "environment": None, "meshes": [m]}


class LiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ex = Exchange(self.tmp.name)
        self.scene = FakeScene()
        self.live = Live(self.scene, self.ex)

    def tearDown(self):
        self.tmp.cleanup()

    def beat(self):
        open(os.path.join(self.ex.out, "heartbeat"), "w").close()

    def ack(self):
        with open(os.path.join(self.ex.out, "status.json"), "w") as f:
            f.write('{"gen": %d}' % self.ex.gen)

    def test_no_service_no_batch(self):
        self.assertIsNone(self.live.tick())
        self.assertIn("qkLiveBridge_start", self.live.note)

    def test_geometry_only_for_new_revisions(self):
        self.beat()
        self.assertIsNotNone(self.live.tick())
        self.assertEqual(self.scene.asked, [[7]])
        self.ack()
        self.assertIsNone(self.live.tick(), "nothing changed")
        self.assertEqual(self.scene.asked, [[7]])
        self.scene.revision = "b"
        self.ack()
        self.assertIsNotNone(self.live.tick())
        self.assertEqual(self.scene.asked, [[7], [7]])

    def test_waits_for_the_last_batch(self):
        self.beat()
        self.live.tick()
        self.scene.revision = "b"
        self.assertIsNone(self.live.tick())
        self.ex.sent_at = time.time() - 10      # the service never answered
        self.assertIsNotNone(self.live.tick())

    def test_camera_from_the_snapshot(self):
        self.beat()
        self.live.tick()
        import json
        name = sorted(os.listdir(self.ex.inbox))[-1]
        with open(os.path.join(self.ex.inbox, name)) as f:
            ops = json.load(f)["ops"]
        cam = [o for o in ops if o["op"] == "camera"][0]
        self.assertEqual(cam["fov"], 40.0)
        self.assertAlmostEqual(cam["aperture"], 1.0)    # 1 cm radius
        self.assertEqual(cam["target"], [0, 0, 0])


class RegionTests(unittest.TestCase):
    def test_region_command_sends_the_op(self):
        import json
        import octane_bridge as kit
        tmp = tempfile.TemporaryDirectory()
        try:
            kit._live = Live(FakeScene(), Exchange(tmp.name))
            kit.region("0.1", "0.2", "0.5", "0.6")
            kit.region()
            ex = kit._live.exchange
            ops = []
            for name in sorted(os.listdir(ex.inbox)):
                with open(os.path.join(ex.inbox, name)) as f:
                    ops += json.load(f)["ops"]
            self.assertEqual(ops, [{"op": "region", "rel": [0.1, 0.2, 0.5, 0.6]}, {"op": "region"}])
        finally:
            kit._live = None
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
