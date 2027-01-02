# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Mesh lights and dome lights (mesh_lights.py), from the snapshot to the
service's nodes."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

from octane_bridge import Exchange, mesh_lights, ops, timeline  # noqa: E402
from octane_bridge.live import merge_transforms  # noqa: E402
from octane_bridge.sync import Sync  # noqa: E402
from test_proxy_service import ProxyServiceTest as Service  # noqa: E402
from test_proxy_service import lua54  # noqa: E402


def at(x):
    return [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [x, 0, 0, 1]]


def mesh(mid=7, x=0.0, **more):
    return dict({"id": mid, "name": "Bulb", "visible": True, "world": at(x), "revision": "a", "tags": ["Default"],
                 "points": [(0, 0, 0), (1, 0, 0), (0, 1, 0)], "polygons": [[0, 1, 2]], "normals": [(0, 0, 1)] * 3},
                **more)


def glow(lid=20, of=7, x=5.0, **more):
    return dict({"id": lid, "kind": "mesh", "mesh": of, "use_mesh_transform": True, "world": at(x), "intensity": 12.0,
                 "color": [1, 0.5, 0.25], "shadows": True, "visible_to_camera": True}, **more)


def snap(meshes, lights, **more):
    return dict({"meshes": meshes, "materials": {}, "lights": lights, "environment": None}, **more)


def op(batch, name):
    return next((o for o in batch if o["op"] == name), None)


class MeshLightTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.sync = Sync(Exchange(self.tmp.name))

    def items(self, *a, **k):
        return op(self.sync.collect(snap(*a, **k)), "objects")["items"]

    def test_the_mesh_goes_on_the_lights_emitter(self):
        sent = self.sync.collect(snap([mesh()], [glow()]))
        light, = op(sent, "lights")["items"]
        self.assertEqual((light["id"], light["kind"], light["color"]), ("20", "MESHLIGHT", [1.0, 0.5, 0.25]))
        self.assertEqual(light["emission"], {"power": 12.0, "surfaceBrightness": True, "doubleSided": True,
                                             "castShadows": True})
        item, = op(sent, "objects")["items"]
        self.assertEqual((item["id"], item["emitter"]), ("7", "20"))
        self.assertTrue(item["key"].endswith("@ml20"))
        self.assertTrue(item["layer"]["camera_visibility"])
        self.assertEqual(self.sync.expect["lights"], [])        # no light node to look for

    def test_a_hidden_mesh_glows_too(self):
        hidden = mesh(visible=False)
        bare = {k: v for k, v in hidden.items() if k not in ("points", "polygons", "normals")}
        self.assertEqual(self.sync.needs_geometry(snap([bare], [glow()])), [7])
        self.assertEqual(self.sync.needs_geometry(snap([bare], [])), [])
        self.assertEqual([i["emitter"] for i in self.items([hidden], [glow()])], ["20"])

    def test_without_the_light_the_mesh_is_itself_again(self):
        self.items([mesh()], [glow()])
        item, = self.items([mesh()], [])
        self.assertNotIn("emitter", item)
        self.assertNotIn("@ml", item["key"])

    def test_where_the_shape_is(self):
        def xs(*lights):
            return {i["id"]: i["matrix"][0][3] for i in self.items([mesh(x=2.0)], list(lights))}
        self.assertEqual(xs(glow()), {"7": 2.0})
        self.assertEqual(xs(glow(use_mesh_transform=False)), {"ml20": 5.0})
        self.assertEqual(xs(glow(), glow(21, use_mesh_transform=False, x=9.0), glow(22)),
                         {"7": 2.0, "ml21": 9.0, "ml22": 2.0})

    def test_a_light_without_its_mesh_is_none(self):
        self.assertEqual(op(self.sync.collect(snap([mesh()], [glow(of=None)])), "lights")["items"], [])

    def test_a_moved_light_moves_its_shape(self):
        full = snap([mesh()], [glow(use_mesh_transform=False)])
        self.sync.collect(full)
        moves = {"meshes": [{"id": 7, "world": at(0.0)}],
                 "lights": [{"id": 20, "kind": "mesh", "world": at(8.0), "intensity": 12.0, "color": [1, 0.5, 0.25],
                             "shadows": True, "visible_to_camera": True}]}
        sent = self.sync.collect_moves(merge_transforms(full, moves))
        self.assertIsNone(op(sent, "lights"))
        self.assertEqual([(i["id"], i["matrix"][0][3]) for i in op(sent, "xform")["items"]], [("ml20", 8.0)])

    def test_the_animation_keys_shape_and_power(self):
        class Scene:
            def snapshot(self, geometry=None, time=None, **_):
                return snap([mesh(x=1.0)], [glow(use_mesh_transform=False, x=float(time), intensity=1.0 + time)])
        anim, _ = timeline.sample(Scene(), [0.0, 1.0, 2.0], Exchange(self.tmp.name), camera="none")
        self.assertEqual([m[0][3] for m in anim["objects"]["ml20"]], [0.0, 1.0, 2.0])
        self.assertNotIn("7", anim["objects"])
        self.assertEqual(anim["lights"]["20"]["power"], [1.0, 2.0, 3.0])


class DomeTest(unittest.TestCase):
    DOME = {"id": 30, "kind": "dome", "radiance": [0.5, 1.0, 1.5], "world": at(0)}

    def env(self, env, *lights):
        with tempfile.TemporaryDirectory() as tmp:
            sync = Sync(Exchange(tmp))
            sent = sync.collect(snap([], list(lights), environment=env))
            self.behind = next((o for o in sent if o.get("node") == "VisibleEnvironment"), None)
            return op(sent, "environment"), sync.dome_note

    def test_it_is_added_to_a_constant(self):
        sent, note = self.env({"kind": "constant", "zenith": [1, 1, 1], "intensity": 2.0}, self.DOME, self.DOME)
        self.assertEqual((sent["color"], sent["power"], note), ([1.5, 2.0, 2.5], 2.0, ""))

    def test_it_is_the_environment_where_there_is_none(self):
        for env in (None, {"kind": "constant", "zenith": [1, 1, 1], "intensity": 0.0}):
            sent, _ = self.env(env, self.DOME)
            self.assertEqual((sent["kind"], sent["color"], sent["power"]), ("color", [0.5, 1.0, 1.5], 1.0))

    def test_it_is_added_to_a_gradient(self):
        sent, _ = self.env({"kind": "four_color", "zenith": [0, 0, 0], "sky": [0, 0, 0], "ground": [0, 0, 0],
                            "nadir": [0, 0, 0], "intensity": 2.0}, self.DOME)
        self.assertEqual(sent["color"], [0.25, 0.5, 0.75])
        self.assertIn("c += color(0.25, 0.5, 0.75);", sent["osl"])

    def test_the_daylight_stays_and_a_note_says_so(self):
        sent, note = self.env({"kind": "physical", "sun": [0, 1, 0], "intensity": 1.0}, self.DOME)
        self.assertEqual(sent["kind"], "daylight")
        self.assertIn("dome", note)

    def test_the_camera_doesnt_see_it(self):
        env = {"kind": "constant", "zenith": [1, 1, 1], "intensity": 2.0}
        self.env(env, self.DOME)
        self.assertEqual(self.behind, dict(ops.environment_op(env), node="VisibleEnvironment"))
        self.env(None, self.DOME)
        self.assertEqual((self.behind["op"], self.behind["color"]), ("environment", [0.0, 0.0, 0.0]))
        self.env(dict(env, visible_to_camera=False), self.DOME)
        self.assertEqual(self.behind["op"], "pluginnode")
        self.env({"kind": "physical", "sun": [0, 1, 0], "intensity": 1.0}, self.DOME)
        self.assertIsNone(self.behind)
        self.env(env)
        self.assertIsNone(self.behind)

    def test_no_dome_changes_nothing(self):
        env = {"kind": "constant", "zenith": [1, 1, 1], "intensity": 2.0}
        self.assertEqual(self.env(env)[0], ops.environment_op(env))
        self.assertIsNone(mesh_lights.radiance([dict(self.DOME, radiance=[0, 0, 0])]))


@unittest.skipIf(lua54 is None, "needs lupa")
class MeshLightServiceTest(Service):
    """The service builds no light node, but the emitter on the mesh."""

    def nodes(self):
        return set(self.plain(self.lua.eval("""function()
          local o = {}
          for _, x in ipairs(octane.project.getSceneGraph().items) do o[#o + 1] = x.name end
          return o end""")()))

    def light(self, kind, **more):
        return {"op": "lights", "items": [dict({
            "id": "20", "kind": kind, "matrix": [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0]], "size": [1, 1],
            "color": [1, 1, 1], "emission": {"power": 12.0}}, **more)]}

    def test_from_an_area_light_to_a_mesh_light_and_back(self):
        self.assertEqual(self.send(self.light("QUAD")), [])
        self.assertIn("Operandi light 20", self.nodes())
        self.assertEqual(self.send(self.light("MESHLIGHT")), [])
        self.assertNotIn("Operandi light 20", self.nodes())
        self.assertIn("Operandi lightmat 20", self.nodes())
        self.assertEqual(self.pin("Operandi lightem 20", "power"), 12.0)
        self.assertEqual(self.send(self.light("QUAD")), [])
        self.assertNotIn("Operandi lightmat 20", self.nodes())


for _name in dir(Service):      # its own tests ran already
    if _name.startswith("test_"):
        setattr(MeshLightServiceTest, _name, None)
del Service

if __name__ == "__main__":
    unittest.main()
