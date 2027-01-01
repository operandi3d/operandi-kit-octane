# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from octane_bridge import Exchange, Live, timeline as animation  # noqa: E402

CAM = {"world": [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 5, 1]], "fov": 40.0,
       "projection": "perspective", "lens_shift": [0, 0], "focus_distance": 5.0,
       "dof": False, "aperture_radius": 0.0}


def at(x):
    return [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [x, 0, 0, 1]]


class TimeScene:
    """A moving cube (x = 2 t), a still one and, when bend is on, a mesh
    whose shape changes with the time."""

    def __init__(self, bend=False):
        self.now = 0.0
        self.still_x = 5.0
        self.bend = bend
        self.asked = 0

    def snapshot(self, geometry=None, time=None):
        self.asked += 1
        t = self.now if time is None else time
        meshes = [{"id": 1, "visible": True, "world": at(2 * t), "revision": "a"},
                  {"id": 2, "visible": True, "world": at(self.still_x), "revision": "b"}]
        if self.bend:
            meshes.append({"id": 3, "visible": True, "world": at(0), "revision": "r%d" % round(t * 24)})
        for m in meshes:
            if geometry is not None and m["id"] in geometry:
                z = float(m["revision"][1:] or 0) if m["id"] == 3 else 0.0
                m.update(points=[(0, 0, z), (1, 0, 0), (0, 1, 0)], polygons=[[0, 1, 2]],
                         tags=["Default"], normals=[(0, 0, 1)] * 3)
        return {"time": {"current": t, "fps": 24.0, "start": 0.0, "end": 0.5},
                "render": {"width": 640, "height": 480}, "camera": dict(CAM),
                "materials": {}, "environment": None, "meshes": meshes}


class SampleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ex = Exchange(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_frame_times_cover_the_range(self):
        times = animation.frame_times({"fps": 24.0, "start": 0.0, "end": 0.5})
        self.assertEqual(len(times), 13)
        self.assertAlmostEqual(times[-1], 0.5)

    def test_only_what_moves_is_keyed(self):
        scene = TimeScene()
        anim, sigs = animation.sample(scene, [0.0, 0.25, 0.5], self.ex)
        self.assertEqual(list(anim["objects"]), ["1"])
        self.assertEqual(anim["objects"]["1"][2][0][3], 1.0)
        self.assertNotIn("camera", anim, "a still camera isn't keyed")
        self.assertEqual(sorted(sigs), [0, 6, 12])
        anim, _ = animation.sample(scene, [0.0, 0.5], self.ex, camera="always")
        self.assertEqual(anim["camera"]["fov"], [40.0, 40.0])

    def test_a_lights_keyed_settings_go_to_their_nodes(self):
        from octane_bridge import Sync

        class Lit(TimeScene):
            toon = False

            def snapshot(self, geometry=None, time=None):
                s = super().snapshot(geometry, time)
                held = {"octane.spreadAngle": 1.0 + time, "octane.doubleSided": float(time > 0.2),
                        "octane.lightPassId": 2, "octane.generalVisibility": time,
                        "octane.analyticLight": 0.0 if self.toon and time else 1.0}
                s["lights"] = [{"id": 7, "kind": "area", "world": at(0), "width": 1.0, "height": 1.0,
                                "user_channels": held}]
                return s
        items = Sync(self.ex).light_items
        anim, _ = animation.sample(Lit(), [0.0, 0.5], self.ex, lights=items)
        pins = anim["lights"]["7"]["pins"]
        self.assertEqual(list(anim["lights"]["7"]), ["pins"])
        self.assertEqual({n: sorted(p) for n, p in pins.items()},
                         {"light": ["analyticLightSpreadAngle"], "em": ["doubleSided"], "layer": ["general_visibility"]})
        self.assertEqual(pins["em"]["doubleSided"], [0.0, 1.0])
        self.assertAlmostEqual(pins["light"]["analyticLightSpreadAngle"][0], 57.29578, 4)
        # it becomes another light in between: nothing Octane could key
        Lit.toon = True
        anim, _ = animation.sample(Lit(), [0.0, 0.5], self.ex, lights=items)
        self.assertNotIn("pins", (anim.get("lights") or {}).get("7", {}))

    def test_a_bending_mesh_gets_a_file_per_sample(self):
        anim, _ = animation.sample(TimeScene(bend=True), [0.0, 0.25, 0.5], self.ex)
        files = anim["meshes"]["3"]["files"]
        self.assertEqual(len(files), 3)
        self.assertEqual(len(set(files)), 3)
        for f in files:
            self.assertTrue(os.path.isfile(os.path.join(self.ex.root, f)))

    def test_a_bending_mesh_gets_its_points_speeds(self):
        import struct
        anim, _ = animation.sample(TimeScene(bend=True), [0.0, 0.25, 0.5], self.ex)
        vels = anim["meshes"]["3"]["vels"]
        self.assertEqual(len(vels), 3)
        with open(os.path.join(self.ex.root, vels[0]), "rb") as f:
            data = f.read()
        speeds = struct.unpack("<9f", data)
        # point 0 rises 6 m in 0.25 s; the others stay
        self.assertEqual(speeds, (0.0, 0.0, 24.0) + (0.0,) * 6)
        self.assertEqual(vels[2], vels[1], "the last sample keeps the speed before it")
        op = animation.velocity_op(anim, 0.26)
        self.assertEqual(op["items"], [{"id": "3", "obj": anim["meshes"]["3"]["files"][1],
                                        "vel": vels[1], "subd": 0}])
        self.assertIsNone(animation.velocity_op({"times": [0.0]}, 0.0))

    def test_a_mesh_with_its_own_speeds_sends_those(self):
        import struct

        class OwnSpeeds(TimeScene):
            def snapshot(self, geometry=None, time=None):
                snap = super().snapshot(geometry, time)
                for m in snap["meshes"]:
                    if m["id"] == 2:
                        m["velocity"] = True
                        if "points" in m:
                            m["velocities"] = [(0, 0, 0), (0, 3, 0), (0, 0, 0)]
                return snap
        anim, _ = animation.sample(OwnSpeeds(), [0.0, 0.25], self.ex)
        vels = anim["meshes"]["2"]["vels"]
        self.assertEqual(len(vels), 2, "a still mesh with a velocity map blurs too")
        with open(os.path.join(self.ex.root, vels[0]), "rb") as f:
            self.assertEqual(struct.unpack("<9f", f.read())[4], 3.0)

    def test_shutter_offsets(self):
        self.assertEqual(animation.shutter_offsets(0.5, 2, 25.0), [-0.01, 0.0, 0.01])
        self.assertEqual(animation.shutter_offsets(1.0, 3, 25.0), [0.0, 0.04])


class LiveAnimationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ex = Exchange(self.tmp.name)
        self.scene = TimeScene()
        self.live = Live(self.scene, self.ex, follow=False)
        open(os.path.join(self.ex.out, "heartbeat"), "w").close()
        self.live.anim_live = True

    def tearDown(self):
        self.tmp.cleanup()

    def batch(self):
        """The ops of one tick (the service acknowledges at once)."""
        before = set(os.listdir(self.ex.inbox))
        self.live.tick()
        with open(os.path.join(self.ex.out, "status.json"), "w") as f:
            f.write('{"gen": %d}' % self.ex.gen)
        new = sorted(set(os.listdir(self.ex.inbox)) - before)
        ops = []
        for name in new:
            with open(os.path.join(self.ex.inbox, name)) as f:
                ops += json.load(f)["ops"]
        return ops

    def names(self, ops):
        return [o["op"] for o in ops]

    def test_scrubbing_sends_only_the_time(self):
        first = self.batch()
        anim = [o for o in first if o["op"] == "animate"]
        self.assertEqual(len(anim), 1)
        with open(os.path.join(self.ex.root, anim[0]["file"])) as f:
            self.assertEqual(len(json.load(f)["times"]), 13)
        self.assertEqual(self.batch(), [], "nothing changed")
        self.scene.now = 0.25
        self.assertEqual(self.batch(), [{"op": "time", "t": 0.25}])

    def test_an_edit_clears_the_animators_and_samples_again_later(self):
        self.batch()
        self.scene.still_x = 7.0
        ops = self.batch()
        self.assertEqual(self.names(ops)[0], "animate")
        self.assertNotIn("file", ops[0], "cleared, not sampled yet")
        self.assertIn("xform", self.names(ops))
        self.live.edited = (self.live.edited[0], self.live.edited[1] - 5)   # the edit rested
        again = self.batch()
        self.assertEqual(self.names(again), ["animate"])
        self.assertIn("file", again[0])

    def test_switching_off_clears_the_animators(self):
        self.batch()
        self.live.anim_live = False
        ops = self.batch()
        self.assertEqual(self.names(ops), ["animate"])
        self.assertIsNone(self.live.baked)
        self.assertEqual(self.batch(), [])

    def test_motion_blur_samples_the_shutter(self):
        self.live.anim_live = False
        self.live.blur = (0.5, 2)
        ops = self.batch()
        anim = [o for o in ops if o["op"] == "animate"][0]
        with open(os.path.join(self.ex.root, anim["file"])) as f:
            data = json.load(f)
        self.assertEqual(len(data["times"]), 3)
        self.assertIn("1", data["objects"])
        self.assertNotIn("velocity", self.names(ops), "nothing bends")

    def test_animation_live_blurs_bending_meshes_too(self):
        self.live.blur = None
        self.assertTrue(self.live.blurs(), "Octane blurs its animators with its own shutter")
        self.live.anim_live = False
        self.assertFalse(self.live.blurs())

    def test_motion_blur_sends_the_speeds_of_a_bending_mesh(self):
        self.scene.bend = True
        self.scene.now = 0.25
        self.live.anim_live = False
        self.live.blur = (2.0, 2)       # a frame either side: the shape changes
        ops = self.batch()
        names = self.names(ops)
        self.assertLess(names.index("animate"), names.index("velocity"))
        self.assertEqual(ops[names.index("velocity")]["items"][0]["id"], "3")


if __name__ == "__main__":
    unittest.main()
