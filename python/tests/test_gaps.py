# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Texture search, animated visibility and material values, the kernel and
the self test report (the gaps filled after the move to its own repo)."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from octane_bridge import Exchange, Live, checkup, ops, textures, timeline  # noqa: E402
from octane_bridge.sync import Sync  # noqa: E402

CAM = {"world": [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 5, 1]], "fov": 40.0,
       "projection": "perspective", "lens_shift": [0, 0], "focus_distance": 5.0,
       "dof": False, "aperture_radius": 0.0}
ID = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]


def write(path, data=b"x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


class TextureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.join(self.tmp.name, "bridge")
        self.home = os.path.join(self.tmp.name, "home")
        os.makedirs(self.root)
        self.finder = textures.Finder(self.root, home=self.home)

    def tearDown(self):
        self.tmp.cleanup()

    def test_an_empty_file_is_not_usable(self):
        f = os.path.join(self.tmp.name, "empty.png")
        write(f, b"")
        self.assertIsNone(self.finder.find(f))
        self.assertIn(f, self.finder.missing)
        self.assertIn("empty.png", self.finder.note())

    def test_path_map_replaces_the_longest_prefix(self):
        real = os.path.join(self.tmp.name, "lib", "wood", "oak.jpg")
        write(real)
        with open(os.path.join(self.root, "path_map.json"), "w") as f:
            json.dump({"D:\\Lib": "/nowhere", "D:\\Lib\\wood": os.path.dirname(real)}, f)
        self.assertEqual(self.finder.find("D:\\Lib\\wood\\oak.jpg"), os.path.realpath(real))
        self.assertEqual(self.finder.note(), "")

    def test_dropbox_part_under_home(self):
        real = os.path.join(self.home, "team Dropbox", "maps", "grass.png")
        write(real)
        hit = self.finder.find("C:/Users/someone/team Dropbox/maps/grass.png")
        self.assertEqual(hit, os.path.realpath(real))

    def test_search_folders_by_name(self):
        real = os.path.join(self.tmp.name, "textures", "brick.png")
        write(real)
        with open(os.path.join(self.root, "path_map.json"), "w") as f:
            json.dump({"search": [os.path.dirname(real)]}, f)
        self.assertEqual(self.finder.find("/old/place/brick.png"), os.path.realpath(real))

    def test_material_op_uses_the_finder(self):
        op = ops.material_op("Wood", {"albedo_tex": "/gone/oak.png", "roughness": 0.4}, self.finder)
        self.assertNotIn("albedoTex", op)
        self.assertIn("oak.png", self.finder.note())


def frames(n):
    return [i / 24.0 for i in range(n)]


class BlinkScene:
    """Mesh 1 hidden from frame 2 on, mesh 2 always there; material Paint
    turns from red to blue, Glass keeps its values; a light changes colour."""

    def snapshot(self, geometry=None, time=None):
        t = 0.0 if time is None else time
        f = int(round(t * 24))
        meshes = [{"id": 1, "visible": f < 2, "world": ID, "revision": "a"},
                  {"id": 2, "visible": True, "world": ID, "revision": "b"}]
        for m in meshes:
            if geometry is not None and m["id"] in geometry:
                m.update(points=[(0, 0, 0), (1, 0, 0), (0, 1, 0)], polygons=[[0, 1, 2]],
                         tags=["Paint"])
        red = max(0.0, 0.8 - 0.4 * f)
        return {"time": {"current": t, "fps": 24.0, "start": 0.0, "end": 3 / 24.0},
                "render": {"width": 64, "height": 64}, "camera": dict(CAM),
                "materials": {"Paint": {"albedo": [red, 0.0, 0.8 - red], "roughness": 0.3},
                              "Glass": {"albedo": [1, 1, 1], "roughness": 0.0}},
                "lights": [{"id": 7, "kind": "point", "world": ID, "intensity": 1.0,
                            "color": [1.0, 1.0 - 0.2 * f, 1.0]}],
                "environment": None, "meshes": meshes}


class AnimationGapTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ex = Exchange(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_visibility_material_and_light_colour_are_keyed(self):
        anim, _ = timeline.sample(BlinkScene(), frames(4), self.ex, camera="none")
        self.assertEqual(anim["visibility"], {"obj": {"1": [True, True, False, False]}})
        paint = anim["materials"]["Paint"]["@root"]
        self.assertEqual(list(paint), ["albedo"])
        self.assertEqual(paint["albedo"]["type"], "list")
        self.assertEqual(json.loads(paint["albedo"]["values"][0]), [0.8, 0.0, 0.0])
        self.assertNotIn("Glass", anim["materials"])
        self.assertEqual(len(anim["lights"]["7"]["color"]), 4)
        self.assertTrue(timeline.is_animated(anim))

    def test_a_texture_driven_value_is_not_keyed(self):
        class Textured(BlinkScene):
            def snapshot(self, geometry=None, time=None):
                s = BlinkScene.snapshot(self, geometry, time)
                s["materials"]["Paint"]["albedo_tex"] = "/some/file.png"
                return s
        anim, _ = timeline.sample(Textured(), frames(4), self.ex, camera="none")
        self.assertNotIn("materials", anim)

    def test_keyed_meshes_stay_behind_a_switch(self):
        sync = Sync(self.ex)
        scene = BlinkScene()
        live = Live(scene, self.ex)
        live.sync = sync
        snap = live.prepare(scene.snapshot(time=0.0))
        sync.collect(snap)
        anim, _ = timeline.sample(scene, frames(4), self.ex, camera="none")
        ops_ = live.keyed_vis(anim, scene.snapshot(time=0.0))
        objects = next(o for o in ops_ if o["op"] == "objects")
        self.assertEqual({o["id"]: o.get("vis") for o in objects["items"]}, {"1": True, "2": None})
        # hidden at frame 2: still listed, only the switch flips
        later = sync.collect(live.prepare(scene.snapshot(time=2 / 24.0)))
        names = [o["op"] for o in later]
        self.assertIn("visibility", names)
        self.assertNotIn("objects", names)
        flip = next(o for o in later if o["op"] == "visibility")
        self.assertEqual(flip["items"], [{"kind": "obj", "id": "1", "on": False}])
        again = sync.collect(live.prepare(scene.snapshot(time=3 / 24.0)))
        self.assertNotIn("visibility", [o["op"] for o in again])


class KernelTests(unittest.TestCase):
    def test_settings_op_names_the_kernel(self):
        op = ops.settings_op({"width": 100, "height": 100}, 1.0, 512, "directlighting")
        self.assertEqual((op["kernel"], op["maxSamples"]), ("directlighting", 512))
        self.assertNotIn("kernel", ops.settings_op({"width": 100, "height": 100}))

    def test_sync_sends_a_kernel_change(self):
        with tempfile.TemporaryDirectory() as d:
            sync = Sync(Exchange(d))
            snap = {"render": {"width": 64, "height": 64}, "meshes": []}
            sync.collect(snap)
            sync.kernel = "info"
            out = sync.collect(snap)
            self.assertEqual([o.get("kernel") for o in out if o["op"] == "settings"], ["info"])
            sync.forget()
            self.assertEqual(sync.kernel, "info")


class PreviewSizeTests(unittest.TestCase):
    def test_the_live_picture_stays_under_the_gpu_limit(self):
        op = ops.settings_op({"width": 1920, "height": 16898}, 1.0)
        self.assertLessEqual(max(op["res"]), ops.PREVIEW_MAX_SIDE)
        self.assertAlmostEqual(op["res"][0] / op["res"][1], 1920 / 16898, places=2)
        self.assertEqual(ops.settings_op({"width": 1920, "height": 1080}, 0.5)["res"], [960, 540])

    def test_a_thin_view_doesnt_ask_for_a_huge_frame(self):
        from octane_bridge.live import follow_view
        view = dict(CAM, aspect=0.05)
        snap = follow_view({"render": {"width": 1920, "height": 1080}, "camera": CAM}, view)
        self.assertLessEqual(snap["render"]["height"], 1920 * 8)


class ThroughViewTests(unittest.TestCase):
    def test_navigating_through_the_render_camera_moves_it_at_once(self):
        from octane_bridge.live import through_view
        moved = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [3, 2, 1, 1]]
        cam = dict(CAM, id=12, fov=30.0)
        view = {"through": True, "world": moved, "fov": 50.0}
        snap = through_view({"camera": cam}, view)
        self.assertEqual(snap["camera"]["world"], moved)
        self.assertEqual(snap["camera"]["fov"], 30.0, "the lens stays the camera's")
        # a view through another camera, or a free view: the render camera stays
        for other in (dict(view, camera=13), dict(view, through=False)):
            self.assertEqual(through_view({"camera": cam}, other)["camera"], cam)
        self.assertEqual(through_view({"camera": cam}, dict(view, camera=12))["camera"]["world"], moved)


class EnvironmentTests(unittest.TestCase):
    def test_a_gradient_goes_as_osl_with_its_colours(self):
        op = ops.environment_op({"kind": "four_color", "intensity": 1.5, "zenith": [0.9] * 3,
                                 "sky": [0.34] * 3, "ground": [0.34] * 3, "nadir": [0.03] * 3,
                                 "sky_exponent": 4.0, "ground_exponent": 2.0})
        self.assertEqual((op["kind"], op["power"]), ("color", 1.5))
        self.assertIn("shader OperandiGradient", op["osl"])
        self.assertIn("pow(1.0 - fabs(s), 2)", op["osl"])
        self.assertIn("color(0.03, 0.03, 0.03)", op["osl"])
        self.assertEqual(len(op["color"]), 3, "the mean colour if OSL fails")
        two = ops.environment_op({"kind": "two_color", "zenith": [1, 0, 0], "nadir": [0, 0, 1]})
        self.assertIn("(1.0 + s) / 2.0", two["osl"])
        const = ops.environment_op({"kind": "constant", "zenith": [0.2, 0.3, 0.4]})
        self.assertNotIn("osl", const)

    def test_daylight_takes_the_sun_disc_and_ground(self):
        op = ops.environment_op({"kind": "physical", "intensity": 1.0, "sun": [0, 1, 0], "haze": 2.0,
                                 "disc_size": 2.0, "ground_albedo": [0.2, 0.3, 0.4]})
        self.assertEqual((op["kind"], op["sunSize"], op["groundColor"]), ("daylight", 2.0, [0.2, 0.3, 0.4]))

    def test_the_daylights_sun_light_isnt_sent_twice(self):
        snap = {"environment": {"kind": "physical", "sun_light": 9},
                "lights": [{"id": 9, "kind": "directional", "world": ID},
                           {"id": 4, "kind": "point", "world": ID}]}
        op = ops.lights_op(snap["lights"], skip=ops.sun_light(snap))
        self.assertEqual([e["id"] for e in op["items"]], ["4"])
        self.assertIsNone(ops.sun_light({"environment": {"kind": "four_color", "sun_light": 9}}))


class SelftestTests(unittest.TestCase):
    def test_all_arrived(self):
        ok, lines = checkup.report({
            "version": "0.8.15", "objects": [{"id": "1", "placed": True, "meshOk": True, "vertices": 8}],
            "materials": [{"mesh": "m", "slot": "Paint", "material": "Operandi mat Paint"}],
            "images": [], "lights": [{"id": "7", "exists": True, "emission": True}],
            "scatters": [], "rt": {p: "x" for p in ("camera", "environment", "mesh", "filmSettings", "kernel")},
            "rendering": "Operandi Render Target"})
        self.assertTrue(ok)
        self.assertIn("all arrived", lines[0])

    def test_problems_are_named(self):
        ok, lines = checkup.report({
            "objects": [{"id": "1", "placed": False}],
            "images": [{"node": "n", "file": "/x.png", "ok": False}],
            "scatters": [{"id": "s", "exists": True, "mesh": True, "instances": 3, "expected": 4}],
            "rt": {}, "errors": ["12:00:00 newest", "11:00:00 older"]})
        self.assertFalse(ok)
        text = "\n".join(lines)
        self.assertIn("not placed: 1", text)
        self.assertIn("missing: /x.png", text)
        self.assertIn("3 of 4 copies", text)
        self.assertIn("newest", text)

    def test_sync_knows_what_octane_should_have(self):
        with tempfile.TemporaryDirectory() as d:
            sync = Sync(Exchange(d))
            scene = BlinkScene()
            snap = scene.snapshot(geometry=[1, 2])
            sync.collect(snap)
            self.assertEqual([o["id"] for o in sync.expect["objects"]], ["1", "2"])
            self.assertEqual(sync.expect["lights"], ["7"])
            self.assertEqual(checkup.op(sync.expect, 5)["gen"], 5)


if __name__ == "__main__":
    unittest.main()
