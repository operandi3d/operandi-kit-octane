# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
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
        self.assertIn("OperandiLiveBridge_start", self.live.note)

    def test_a_new_octane_gets_the_whole_scene_again(self):
        # Live on before Octane runs: the scene goes into the inbox; the
        # Octane started afterwards answers with its own boot and gets all
        # of it again, as Sync does (a headless start on Windows, #41)
        self.live.resend()
        self.assertEqual(self.scene.asked, [[7]])
        self.beat()
        with open(os.path.join(self.ex.out, "status.json"), "w") as f:
            f.write('{"gen": %d, "boot": "b1"}' % self.ex.gen)
        self.assertIsNotNone(self.live.tick())
        self.assertEqual(self.scene.asked, [[7], [7]])
        # the same Octane: no second resend
        with open(os.path.join(self.ex.out, "status.json"), "w") as f:
            f.write('{"gen": %d, "boot": "b1"}' % self.ex.gen)
        self.live.tick()
        self.assertEqual(self.scene.asked, [[7], [7]])
        # Octane restarted
        with open(os.path.join(self.ex.out, "status.json"), "w") as f:
            f.write('{"gen": %d, "boot": "b2"}' % self.ex.gen)
        self.live.tick()
        self.assertEqual(self.scene.asked, [[7], [7], [7]])

    def test_a_status_without_a_boot_is_no_other_octane(self):
        # a second reset there takes the comps away again
        self.beat()
        with open(os.path.join(self.ex.out, "status.json"), "w") as f:
            f.write('{"gen": 0, "boot": "b1"}')
        self.live.tick()
        self.ack()
        self.live.resend()
        self.assertEqual(self.live.boot, "b1")
        sent, resets = len(self.scene.asked), self.live.sync.resets
        with open(os.path.join(self.ex.out, "status.json"), "w") as f:
            f.write('{"gen": %d, "boot": "b1"}' % self.ex.gen)
        self.live.tick()
        self.assertEqual((len(self.scene.asked), self.live.sync.resets), (sent, resets))

    def test_geometry_only_for_new_revisions(self):
        self.beat()
        self.assertIsNotNone(self.live.tick())
        self.assertEqual(self.scene.asked, [[7]])
        self.ack()
        self.assertIsNone(self.live.tick(), "nothing changed")
        self.assertEqual(self.scene.asked, [[7]])
        self.scene.revision = "b"
        self.ack()
        self.live.refresh()             # the next full snapshot is due
        self.assertIsNotNone(self.live.tick())
        self.assertEqual(self.scene.asked, [[7], [7]])

    def test_waits_for_the_last_batch(self):
        self.beat()
        self.live.tick()
        self.scene.revision = "b"
        self.live.refresh()
        self.assertIsNone(self.live.tick())
        self.ex.sent_at = time.time() - 10      # the service never answered
        self.assertIsNotNone(self.live.tick())

    def test_between_full_snapshots_only_the_camera(self):
        self.beat()
        calls = []
        real = self.scene.snapshot

        def counted(*a, **k):
            calls.append(a or k)
            return real(*a, **k)
        self.scene.snapshot = counted
        self.live.instant = False       # Send Moves at Once (on by default) asks every tick
        self.live.tick()
        self.assertEqual(len(calls), 2, "the snapshot and the new mesh's geometry")
        self.ack()
        self.scene.revision = "b"           # an edit: waits for the next full snapshot
        self.live.tick()
        self.assertEqual(len(calls), 2, "no full snapshot before it is due")
        self.assertGreaterEqual(self.live.next_full - time.time(), 0.4)
        self.live.next_full = 0.0
        self.ack()
        self.assertIsNotNone(self.live.tick())
        self.assertEqual(len(calls), 4)

    def test_a_navigated_view_sends_only_its_newest_camera(self):
        import json
        eye = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 5, 1]]

        def at(x):
            eye[3] = [x, 0, 5, 1]
        self.live.follow = False
        self.scene.view_camera = lambda: {"world": [list(r) for r in eye], "through": True}
        self.beat()
        self.assertIsNone(self.live.follow_camera(), "no scene sent yet")
        self.live.tick()
        at(1.0)
        self.assertIsNone(self.live.follow_camera(), "Octane still has the last batch")
        at(2.0)
        self.ack()
        asked = list(self.scene.asked)
        gen = self.live.follow_camera()
        self.assertIsNotNone(gen)
        with open(os.path.join(self.ex.inbox, "%012d.json" % gen)) as f:
            ops = json.load(f)["ops"]
        self.assertEqual([o["op"] for o in ops], ["camera"])
        self.assertEqual(ops[0]["pos"][0], 2.0, "the one in between is left out")
        self.assertEqual(self.scene.asked, asked, "no scene snapshot for it")
        self.ack()
        self.assertIsNone(self.live.follow_camera(), "nothing moved since")

    def test_a_waiting_camera_is_replaced_by_the_newer_one(self):
        import json
        x = [0.0]
        self.live.follow = False
        self.scene.view_camera = lambda: {
            "world": [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [x[0], 0, 5, 1]], "through": True}
        self.beat()
        self.live.tick()
        for name in os.listdir(self.ex.inbox):      # the service took it
            os.remove(os.path.join(self.ex.inbox, name))
        self.ack()
        x[0] = 1.0
        self.assertIsNotNone(self.live.follow_camera())
        x[0] = 2.0
        self.assertIsNotNone(self.live.follow_camera(), "the first one still waits")
        waiting = os.listdir(self.ex.inbox)
        self.assertEqual(waiting, ["%012d.json" % self.ex.gen])
        with open(os.path.join(self.ex.inbox, waiting[0])) as f:
            self.assertEqual(json.load(f)["ops"][0]["pos"][0], 2.0)
        self.ex.withdraw(self.ex.gen)               # taken, not answered yet
        x[0] = 3.0
        self.assertIsNone(self.live.follow_camera())

    def test_a_waiting_scene_is_never_replaced(self):
        self.live.follow = False
        self.beat()
        self.live.tick()
        self.scene.view_camera = lambda: {"world": IDENT, "through": True}
        self.assertIsNone(self.live.follow_camera())
        self.assertEqual(len(os.listdir(self.ex.inbox)), 1)

    def test_another_octane_waits_for_the_whole_scene(self):
        self.beat()
        self.live.tick()
        with open(os.path.join(self.ex.out, "status.json"), "w") as f:
            f.write('{"gen": %d, "boot": "new"}' % self.ex.gen)
        self.scene.view_camera = lambda: {"world": IDENT, "through": True}
        self.assertIsNone(self.live.follow_camera())

    def test_the_service_learns_that_the_view_shows_the_shared_frame(self):
        import json

        def settings():
            name = sorted(os.listdir(self.ex.inbox))[-1]
            with open(os.path.join(self.ex.inbox, name)) as f:
                return [o for o in json.load(f)["ops"] if o["op"] == "settings"][0]
        self.live.resend()
        self.assertNotIn("sharedView", settings())
        self.live.sync.shared_view = True
        self.live.resend()
        self.assertIs(settings()["sharedView"], True)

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


VIEW = {"view": "Perspective", "through": False, "aspect": 2.0, "fov": 70.0,
        "world": [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [3, 0, 8, 1]],
        "projection": "perspective", "lens_shift": [0, 0], "focus_distance": 8.0,
        "dof": False, "aperture_radius": 0.0}


class ViewScene(FakeScene):
    def __init__(self):
        super().__init__()
        self.view = dict(VIEW)

    def view_camera(self):
        return self.view


class FollowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ex = Exchange(self.tmp.name)
        self.scene = ViewScene()
        self.live = Live(self.scene, self.ex)
        open(os.path.join(self.ex.out, "heartbeat"), "w").close()

    def tearDown(self):
        self.tmp.cleanup()

    def sent(self):
        import json
        ops = []
        for name in sorted(os.listdir(self.ex.inbox)):
            with open(os.path.join(self.ex.inbox, name)) as f:
                ops += json.load(f)["ops"]
        return ops

    def ack(self):
        with open(os.path.join(self.ex.out, "status.json"), "w") as f:
            f.write('{"gen": %d}' % self.ex.gen)

    def test_the_camera_follows_the_view_at_its_aspect(self):
        self.live.tick()
        ops = self.sent()
        cam = [o for o in ops if o["op"] == "camera"][-1]
        self.assertEqual(cam["pos"], [3, 0, 8])
        self.assertEqual(cam["fov"], 70.0)
        res = [o for o in ops if o["op"] == "settings"][-1]["res"]
        self.assertEqual(res, [320, 160])           # 640 wide at 2:1, half size
        self.ack()
        self.scene.view = dict(VIEW, world=VIEW["world"][:3] + [[0, 0, 9, 1]])
        self.live.tick()
        later = [o for o in self.sent() if o["op"] == "camera"]
        self.assertEqual(later[-1]["pos"], [0, 0, 9], "navigating moves Octane's camera")

    def test_camera_view_and_render_camera_keep_the_render_camera(self):
        self.scene.view["through"] = True
        self.live.tick()
        cam = [o for o in self.sent() if o["op"] == "camera"][-1]
        self.assertEqual(cam["pos"], [0, 0, 5])
        self.ack()
        self.scene.view["through"] = False
        self.live.follow = False
        self.assertIsNone(self.live.tick(), "nothing changed for the render camera")

    def test_a_view_query_that_fails_keeps_the_render_camera(self):
        def refuse():
            raise RuntimeError("operandi.view.camera isn't a query")
        self.scene.view_camera = refuse
        self.live.tick()
        cam = [o for o in self.sent() if o["op"] == "camera"][-1]
        self.assertEqual(cam["pos"], [0, 0, 5])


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


class MovesTests(unittest.TestCase):
    """Send Moves at Once: between full snapshots the transforms query."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ex = Exchange(self.tmp.name)
        self.scene = FakeScene()
        self.z = 0.0
        real = self.scene.snapshot
        test = self

        def snapshot(geometry=None, transforms=False):
            if transforms:
                world = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, test.z, 1]]
                return {"camera": CAM, "lights": [], "meshes": [{"id": 7, "visible": True, "world": world}]}
            return real(geometry)
        self.scene.snapshot = snapshot
        self.live = Live(self.scene, self.ex, follow=False)
        open(os.path.join(self.ex.out, "heartbeat"), "w").close()

    def tearDown(self):
        self.tmp.cleanup()

    def ack(self):
        with open(os.path.join(self.ex.out, "status.json"), "w") as f:
            f.write('{"gen": %d}' % self.ex.gen)

    def last_ops(self):
        import json
        name = sorted(os.listdir(self.ex.inbox))[-1]
        with open(os.path.join(self.ex.inbox, name)) as f:
            return json.load(f)["ops"]

    def test_a_move_goes_out_before_the_next_full_snapshot(self):
        self.assertTrue(self.live.instant, "on by default")
        self.live.instant = False
        self.live.tick()
        self.ack()
        self.z = 2.0                    # the cube moved
        self.assertIsNone(self.live.tick(), "off: it waits for the full snapshot")
        self.live.instant = True
        self.assertIsNotNone(self.live.tick())
        ops = self.last_ops()
        self.assertEqual([o["op"] for o in ops], ["xform"])
        self.assertEqual(ops[0]["items"][0]["id"], "7")
        self.ack()
        self.assertIsNone(self.live.tick(), "nothing moved since")

    def test_an_operandi_without_the_query_turns_it_off(self):
        def old(geometry=None):
            return FakeScene.snapshot(self.scene, geometry)
        self.live.tick()
        self.ack()
        self.scene.snapshot = old
        self.live.instant = True
        self.live.tick()
        self.assertFalse(self.live.instant)
        self.assertIn("newer Operandi", self.live.note)
