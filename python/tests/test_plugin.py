# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Scenes made with Octane's plug-in for the reference (plugin.py): the
records Operandi's LXO import keeps, turned into the service's ops.

The records here are written by hand in the shape the snapshot gives them
(`operandi.scene_snapshot(lxo=True)["lxo"]`); no saved scenes are used."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from octane_bridge import plugin  # noqa: E402
from octane_bridge.sync import Sync  # noqa: E402


def item(id, kind, name="", channels=None, links=(), channel_links=(), item_id=None, gradients=None):
    out = {"id": id, "kind": kind, "name": name, "channels": dict(channels or {}),
           "links": [{"graph": g, "to": t, "ordinal": o} for g, t, o in links],
           "channel_links": [{"graph": "chanLinks", "from": f, "to": t, "to_channel": c}
                             for f, t, c in channel_links]}
    if item_id is not None:
        out["item"] = item_id
    if gradients:
        out["gradients"] = gradients
    return out


def scene_records():
    return {"source": "plugin.lxo", "items": [
        item(1, "polyRender", channels={"oc_kernel": "DirectLighting", "oc_maxsamples": 300,
                                        "oc_GI_mode": "Diffuse", "oc_renderPasses": 1,
                                        "oc_renderPassDiffuse": 1, "oc_lightID_s": 1, "oc_lightID_e": 0}),
        # Shader Tree: two masks for the tag "Paper"; the upper one (ordinal 0) wins
        item(2, "mask", "Paper top", {"ptag": "Paper", "enable": 1}, links=[("parent", 1, 0)]),
        item(3, "material.octaneRenderer", "top", {"enable": 1, "oc_materialnode": 0.0},
             links=[("parent", 2, 0)]),
        item(4, "cmOctaneUniversalmat", "Paper mat",
             {"enable": 1, "draw": "sel", "brdf": "GGX", "roughness": 0.25, "output": 0.0,
              "albedo": 0.7},
             links=[("channelItems", 3, 0)], channel_links=[("output", 3, "oc_materialnode")]),
        item(5, "cmOctaneRgbSpectrum", "Albedo", {"color.R": 0.8, "color.G": 0.2, "color.B": 0.1},
             channel_links=[("output", 4, "albedo")]),
        item(6, "mask", "Paper lower", {"ptag": "Paper"}, links=[("parent", 1, 1)]),
        item(7, "material.octaneRenderer", "lower", {"oc_materialnode": 0.0},
             links=[("parent", 6, 0)]),
        item(8, "cmOctaneDiffusemat", "Lower mat", {}, channel_links=[("output", 7, "oc_materialnode")]),
        # a mask by part: not yet, left to Operandi's own material
        item(9, "mask", "By part", {"ptag": "Lid", "ptyp": "Part"}, links=[("parent", 1, 2)]),
        item(10, "material.octaneRenderer", "part", {}, links=[("parent", 9, 0)]),
        item(11, "cmOctaneGlossymat", "Part mat", {}, channel_links=[("output", 10, "oc_materialnode")]),
        # camera with the plug-in's channels
        item(20, "camera", "Cam", {"oc_cameraType": "Panoramic", "oc_cameramode": "Cylindrical",
                                   "oc_useModoFStop": 1, "oc_aperture": 3.0,
                                   "oc_useModoFocusDistance": 0, "oc_focalDepth": 2.5,
                                   "oc_exposure": 2.0, "oc_response": "r401"}, item_id=21),
        # environment with its Modo colours below it
        item(30, "environment", "Env", {"oc_environment": "TextureEnvironment", "oc_power": 2.0,
                                        "oc_useModoEnvironmentPower": 0,
                                        "oc_envLightPassMaskID_s": 0}),
        item(31, "envMaterial", "", {"zenColor.R": 1, "zenColor.G": 0, "zenColor.B": 0,
                                     "skyColor.R": 0, "skyColor.G": 1, "skyColor.B": 0},
             links=[("parent", 30, 0)]),
        # a mesh with Octane subdivision and visibility switches
        item(40, "mesh", "Sheet", {"oc_octaneSubd": 2, "oc_camera_visibility": 0,
                                   "oc_customAov": "CustomAOV3", "oc_meshLightPassMaskID_1": 0},
             item_id=41),
        item(50, "cmOctaneGradient2", "Ramp", {}, gradients={"gradient.R": [[0, 0], [1, 1]],
                                                            "gradient.G": [[0, 0], [1, 0.5]],
                                                            "gradient.B": [[0, 1], [1, 1]]}),
    ]}


class PluginTests(unittest.TestCase):
    def setUp(self):
        self.pl = plugin.PluginScene({"items": scene_records()["items"]})

    def test_a_tag_gets_the_topmost_octane_material_as_a_node_tree(self):
        mats = self.pl.materials()
        t = mats["Paper"]
        self.assertEqual(t["cm"], "Universalmat")
        self.assertEqual(t["values"]["brdf"], 2)           # GGX, from the channel hints
        self.assertEqual(t["values"]["roughness"], 0.25)
        self.assertNotIn("enable", t["values"])
        self.assertNotIn("albedo", t["values"])            # linked: a node instead
        self.assertEqual(t["links"]["albedo"]["cm"], "RgbSpectrum")
        self.assertEqual(t["links"]["albedo"]["values"]["color"], [0.8, 0.2, 0.1])

    def test_a_mask_by_part_is_left_to_operandis_material(self):
        self.assertNotIn("Lid", self.pl.materials())
        self.assertIsNone(self.pl.material_op("Lid", "Lid"))

    def test_the_material_op_carries_the_tree_and_its_signature(self):
        op = self.pl.material_op("Paper", "Paper")
        self.assertEqual(op["kind"], "tree")
        self.assertEqual(op["tree"]["cm"], "Universalmat")
        self.assertEqual(len(op["sig"]), 32)

    def test_kernel_camera_and_environment_come_from_the_oc_channels(self):
        self.assertEqual(self.pl.kernel(), "directlighting")
        ops = {(o["op"], o.get("node")): o for o in self.pl.settings_ops(21)}
        kern = ops[("pluginnode", "Kernel")]["values"]
        self.assertEqual(kern["maxsamples"], 300)
        self.assertEqual(kern["GI_mode"], 4)                # Diffuse
        self.assertEqual(kern["globalLightIdMask"], 1)       # sunlight on, environment off
        aovs = ops[("aovs", None)]
        self.assertTrue(aovs["on"])
        self.assertEqual(aovs["values"]["renderPassDiffuse"], 1)
        cam = ops[("pluginnode", "Camera")]
        self.assertEqual(cam["nt"], "NT_CAM_PANORAMIC")
        self.assertEqual(cam["values"]["cameramode"], 1)     # Cylindrical
        self.assertNotIn("aperture", cam["values"])          # Modo's f-stop is used
        self.assertEqual(cam["values"]["focalDepth"], 2.5)   # the plug-in's own focus
        self.assertNotIn("cameraType", cam["values"])
        self.assertEqual(ops[("pluginnode", "Imager")]["values"]["exposure"], 2.0)
        env = ops[("pluginnode", "Environment")]
        self.assertEqual(env["nt"], "NT_ENV_TEXTURE")
        self.assertEqual(env["values"]["power"], 2.0)
        self.assertEqual(env["values"]["lightPassMask"], 0)
        grad = ops[("environment", None)]                     # the Modo gradient as OSL
        self.assertEqual(grad["kind"], "color")
        self.assertIn("OperandiGradient", grad["osl"])
        self.assertEqual(grad["power"], 2.0)

    def test_meshes_get_subdivision_and_object_layer(self):
        m = self.pl.mesh_settings()[41]
        self.assertEqual(m["subd"], 2)
        self.assertFalse(m["layer"]["camera_visibility"])
        self.assertEqual(m["layer"]["customAov"], 2)
        self.assertEqual(m["layer"]["lightPassMask"], 0)

    def test_the_files_render_switch_wins_over_visibility(self):
        pl = plugin.PluginScene({"items": [
            item(1, "mesh", "Hidden light card", {"visible": "off", "render": "on"}, item_id=2),
            item(3, "mesh", "Sweep", {"render": "off"}, item_id=4),
            item(5, "mesh", "Plain", {"render": "default"}, item_id=6)]})
        self.assertEqual(pl.render_switches(), {2: True, 4: False})

    def test_plugin_light_settings_change_the_light_entry(self):
        pl = plugin.PluginScene({"items": [
            item(60, "areaLight", "Key", {"oc_octaneLight": 1, "oc_lightPassId": 3,
                                          "oc_castShadows": 0, "oc_general_visibility": 0.5},
                 item_id=61),
            item(62, "lightMaterial", "", {}, links=[("parent", 60, 0)]),
            item(63, "cmOctaneRgbSpectrum", "Tint", {"color.R": 1, "color.G": 0.5, "color.B": 0},
                 channel_links=[("output", 62, "lightCol")]),
            item(64, "sunLight", "Sun", {"oc_lightPassId": 1}, item_id=65)]})
        e = {"id": "61", "kind": "QUAD", "emission": {"power": 2.0}, "layer": {}}
        self.assertTrue(plugin.apply_light(pl, e, pl.lights_by_item()[61]))
        self.assertEqual(e["kind"], "QUADLIGHT")
        self.assertEqual(e["emission"], {"power": 2.0, "lightPassId": 3, "castShadows": False})
        self.assertEqual(e["layer"]["general_visibility"], 0.5)
        self.assertEqual(e["colorTex"]["cm"], "RgbSpectrum")
        # a sun without "Octane Light": the plug-in makes no light of it
        self.assertFalse(plugin.apply_light(pl, {"id": "65", "kind": "DIRLIGHT"},
                                            pl.lights_by_item()[65]))

    def test_gradients_become_control_points(self):
        t = self.pl.tree(self.pl.items[50])
        self.assertEqual(t["values"]["@gradient"], [[0.0, [0.0, 0.0, 1.0]], [1.0, [1.0, 0.5, 1.0]]])

    def test_a_scene_without_plugin_records_gives_none(self):
        self.assertIsNone(plugin.PluginScene.from_snapshot({"lxo": {"items": [item(1, "mask")]}}))
        self.assertIsNone(plugin.PluginScene.from_snapshot({}))


class FakeExchange:
    def __init__(self, root):
        self.root = root

    def write_mesh(self, key, text):
        return key + ".obj"


class SyncTests(unittest.TestCase):
    def snap(self):
        return {"render": {"width": 640, "height": 480},
                "camera": {"id": 21, "world": [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 5, 1]],
                           "fov": 40.0},
                "materials": {"Paper": {"albedo": [0.5, 0.5, 0.5]}, "Other": {"albedo": [1, 1, 1]}},
                "environment": None,
                "outputs": [],
                "meshes": [{"id": 41, "name": "Sheet", "visible": True, "revision": "r1",
                            "world": [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]],
                            "points": [[0, 0, 0], [1, 0, 0], [1, 1, 0]], "polygons": [[0, 1, 2]],
                            "tags": ["Paper"]}],
                "lxo_kept": {"source": "plugin.lxo", "items": 17}}

    def test_sync_sends_the_plugin_material_and_settings(self):
        with tempfile.TemporaryDirectory() as d:
            s = Sync(FakeExchange(d))
            snap = self.snap()
            self.assertTrue(s.wants_plugin(snap))
            s.set_plugin(scene_records(), snap["lxo_kept"])
            self.assertFalse(s.wants_plugin(snap))
            self.assertEqual(s.kernel, "directlighting")
            out = s.collect(snap)
            kinds = [(o["op"], o.get("kind") or o.get("node")) for o in out]
            self.assertIn(("material", "tree"), kinds)
            self.assertIn(("material", "universal"), kinds)      # "Other": Operandi's own
            self.assertIn(("pluginnode", "Camera"), kinds)
            # only the plug-in's environment (its Modo gradient), not Operandi's
            envs = [o for o in out if o["op"] == "environment"]
            self.assertEqual(len(envs), 1)
            self.assertIn("osl", envs[0])
            objs = next(o for o in out if o["op"] == "objects")
            self.assertEqual(objs["items"][0]["subd"], 2)
            self.assertFalse(objs["items"][0]["layer"]["camera_visibility"])
            # the camera op comes again after the remade camera node
            names = [o["op"] for o in out]
            self.assertGreater(len(names) - 1 - names[::-1].index("camera"),
                               names.index("pluginnode"))


if __name__ == "__main__":
    unittest.main()


class SoakFixTests(unittest.TestCase):
    """Findings of the parameter soak (FINDINGS.md)."""

    def test_render_layer_info_pass_settings_and_clay_get_their_own_ops(self):
        pl = plugin.PluginScene({"items": [item(1, "polyRender", channels={
            "oc_kernel": "PathTracing", "oc_RL_layerId": 3, "oc_RL_invert": 1,
            "oc_RP_zDepthMax": 12.0, "oc_clayMode": "ColoredClay", "oc_renderPassZ": 1})]})
        ops = {(o["op"], o.get("node")): o for o in pl.settings_ops(None)}
        kern = ops[("pluginnode", "Kernel")]["values"]
        for k in ("RL_layerId", "layerId", "RP_zDepthMax", "zDepthMax", "clayMode"):
            self.assertNotIn(k, kern)
        layer = ops[("pluginnode", "RenderLayer")]
        self.assertEqual((layer["nt"], layer["rtPin"]), ("NT_RENDER_LAYER", "renderLayer"))
        self.assertEqual(layer["values"]["layerId"], 3)
        self.assertEqual(ops[("aovs", None)]["values"]["zDepthMax"], 12.0)
        self.assertEqual(ops[("clay", None)]["mode"], "color")

    def test_clay_mode_by_name_or_number(self):
        self.assertEqual(plugin._clay_mode(0), "normal")
        self.assertEqual(plugin._clay_mode("1"), "clay")
        self.assertEqual(plugin._clay_mode("Clay"), "clay")
        self.assertEqual(plugin._clay_mode(2.0), "color")

    def test_deep_channel_kernel_is_the_info_kernel(self):
        self.assertEqual(plugin.KERNELS["deepchannelkernel"], "info")

    def test_a_points_only_mesh_is_not_written_as_an_obj(self):
        with tempfile.TemporaryDirectory() as d:
            s = Sync(FakeExchange(d))
            snap = {"render": {"width": 64, "height": 64}, "materials": {}, "environment": None,
                    "meshes": [{"id": 5, "name": "Points", "visible": True, "revision": "p",
                                "world": [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]],
                                "points": [[0, 0, 0], [1, 0, 0]], "polygons": [], "tags": []}]}
            out = s.collect(snap)
            objs = [o for o in out if o["op"] == "objects"]
            self.assertTrue(all(not o["items"] for o in objs))
            self.assertFalse([f for _, _, fs in os.walk(d) for f in fs if f.endswith(".obj")])

    def test_the_plugins_orthographic_switch_wins(self):
        pl = plugin.PluginScene({"items": [item(9, "camera", "Cam", {"oc_orthographic": 1}, item_id=21)]})
        self.assertEqual(pl.camera_overrides(21), {"orthographic": True})
        self.assertEqual(plugin.PluginScene({"items": []}).camera_overrides(21), {})

    def test_a_daylight_without_a_sun_light_has_its_sun_at_the_zenith(self):
        pl = plugin.PluginScene({"items": [item(6, "environment", "Env",
                                                {"oc_environment": "DaylightEnvironmentLight"})]})
        env = next(o for o in pl.settings_ops(None, []) if o.get("node") == "Environment")
        self.assertEqual(env["values"]["sundir"], [0.0, 1.0, 0.0])

    def test_a_visible_environment_goes_on_its_own_pin(self):
        pl = plugin.PluginScene({"items": [
            item(6, "environment", "Light", {"oc_environment": "DaylightEnvironmentLight",
                                             "oc_environmentUse": "LightingEnvironment"}),
            item(7, "environment", "Seen", {"oc_environment": "TextureEnvironment",
                                            "oc_environmentUse": "VisibleEnvironment",
                                            "oc_power": 2.0, "oc_useModoEnvironmentPower": 0})]})
        ops = {(o["op"], o.get("node")): o for o in pl.settings_ops(None, [])}
        self.assertEqual(ops[("pluginnode", "Environment")]["nt"], "NT_ENV_DAYLIGHT")
        vis = ops[("pluginnode", "VisibleEnvironment")]
        self.assertEqual((vis["nt"], vis["rtPin"]), ("NT_ENV_TEXTURE", "visibleEnvironment"))
        self.assertEqual(vis["values"]["power"], 2.0)
        self.assertIn(("graphpin", "VisibleEnvironment"), ops)
        one = plugin.PluginScene({"items": [item(6, "environment", "Light",
                                                 {"oc_environment": "DaylightEnvironmentLight"})]})
        self.assertIn(("droppins", "VisibleEnvironment"),
                      {(o["op"], o.get("node")) for o in one.settings_ops(None, [])})

    def test_an_environment_the_camera_doesnt_see(self):
        from octane_bridge import ops
        op = ops.visible_environment_op({"kind": "constant", "visible_to_camera": False})
        self.assertEqual((op["op"], op["rtPin"], op["values"]["power"]),
                         ("pluginnode", "visibleEnvironment", 0.0))
        self.assertEqual(ops.visible_environment_op({"kind": "constant"})["op"], "droppins")

    def test_the_plugins_lens_values_win_when_modos_are_off(self):
        pl = plugin.PluginScene({"items": [item(9, "camera", "Cam", {
            "oc_useModoFilmOffset": 0, "oc_lensShift.X": 0.2, "oc_lensShift.Y": 0.0,
            "oc_useModoFStop": 0, "oc_aperture": 3.0}, item_id=21)]})
        self.assertEqual(pl.camera_overrides(21), {"orthographic": False, "aperture": 3.0,
                                                  "lensShift": [0.2, 0.0]})

    def test_a_mesh_with_an_orbx_proxy(self):
        with tempfile.TemporaryDirectory() as d:
            orbx = os.path.join(d, "tree.orbx")
            with open(orbx, "w") as f:
                f.write("x")
            pl = plugin.PluginScene({"items": [item(40, "mesh", "Tree", {
                "oc_proxyFilename": orbx, "oc_proxyDelay": 2.0,
                "oc_proxySetCustomTime": 1, "oc_proxyCustomTimeStart": 0.0,
                "oc_proxyCustomTimeEnd": 1.5}, item_id=41)]})
            px = pl.mesh_settings()[41]["proxy"]
            self.assertEqual(os.path.realpath(px["file"]), os.path.realpath(orbx))
            self.assertEqual((px["delay"], px["range"]), (2.0, [0.0, 1.5]))
            self.assertNotIn("speed", px)
            missing = plugin.PluginScene({"items": [item(40, "mesh", "Tree", {
                "oc_proxyFilename": os.path.join(d, "gone.orbx")}, item_id=41)]})
            self.assertNotIn(41, missing.mesh_settings())


class SoakRun4Tests(unittest.TestCase):
    def test_use_modo_switches_take_the_environment_items_own_values(self):
        env = item(6, "environment", "Env", {"oc_environment": "DaylightEnvironmentLight",
                                             "oc_power": 0.25, "oc_northoffset": 0.25,
                                             "oc_iblGamma": 2.0, "radiance": 1.5})
        vals = plugin.PluginScene({"items": [env]}).settings_ops(None, [])
        node = [o for o in vals if o.get("node") == "Environment" and o["op"] == "pluginnode"][0]
        self.assertEqual(node["values"]["power"], 1.5)
        self.assertNotIn("northoffset", node["values"])
        self.assertNotIn("iblGamma", node["values"])

    def test_paths_of_the_reference_app_are_found(self):
        with tempfile.TemporaryDirectory() as d:
            scenes = os.path.join(d, "scenes")
            os.makedirs(os.path.join(d, "assets"))
            os.makedirs(scenes)
            img = os.path.join(d, "assets", "checker.png")
            with open(img, "wb") as f:
                f.write(b"png")
            self.assertEqual(plugin._native_path("../assets/checker.png",
                                                 os.path.join(scenes, "a.lxo")),
                             os.path.normpath(img))
        self.assertEqual(plugin._native_path("Users:leo/sky.png"), "/Users/leo/sky.png")
        self.assertEqual(plugin._native_path("C:/tex/a.png"), "C:/tex/a.png")
        self.assertEqual(plugin._native_path("/abs/a.png", "/x/s.lxo"), "/abs/a.png")

    def test_the_plugins_aperture_focuses_where_the_camera_does(self):
        recs = [item(20, "camera", "Cam", {"oc_useModoFStop": 0, "oc_aperture": 1.0}, item_id=21)]
        s = Sync(None)
        s.plugin = plugin.PluginScene({"items": recs})
        cam = {"id": 21, "world": [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 5, 1]],
               "fov": 50.0, "focus_distance": 4.0}
        op = s._camera_op({"camera": cam}, {})
        self.assertEqual(op["aperture"], 1.0)
        self.assertEqual(op["focalDepth"], 4.0)

    def test_the_plugin_renders_modos_orthographic_camera_in_perspective(self):
        # soak run 10: only the plug-in's own switch makes it orthographic
        recs = [item(20, "camera", "Cam", {}, item_id=21)]
        s = Sync(None)
        s.plugin = plugin.PluginScene({"items": recs})
        cam = {"id": 21, "world": [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 5, 1]],
               "fov": 50.0, "focus_distance": 4.0, "projection": "orthographic", "ortho_width": 6.0}
        op = s._camera_op({"camera": cam}, {})
        self.assertFalse(op["orthographic"])
        self.assertNotIn("scale", op)
        s.plugin = plugin.PluginScene({"items": [item(20, "camera", "Cam", {"oc_orthographic": 1},
                                                      item_id=21)]})
        op = s._camera_op({"camera": cam}, {})
        self.assertTrue(op["orthographic"])
        self.assertEqual(op["scale"], 6.0)


class SoakRun8Tests(unittest.TestCase):
    def _env_ops(self, channels, children=()):
        recs = [item(6, "environment", "Env", channels)] + list(children)
        return plugin.PluginScene({"items": recs}).settings_ops(None, [])

    def test_the_planetary_sun_stands_at_the_zenith(self):
        ops = self._env_ops({"oc_environment": "PlanetaryEnvironment"})
        node = [o for o in ops if o.get("node") == "Environment" and o["op"] == "pluginnode"][0]
        self.assertEqual(node["nt"], "NT_ENV_PLANETARY")
        self.assertEqual(node["values"]["sundir"], [0.0, 1.0, 0.0])

    def test_use_rgb_color_puts_the_plugins_colour_on_the_texture(self):
        ops = self._env_ops({"oc_environment": "TextureEnvironment", "oc_useRgbColor": 1,
                             "oc_rgbColor.R": 0.7, "oc_rgbColor.G": 0.7, "oc_rgbColor.B": 0.7})
        pins = [o for o in ops if o["op"] == "graphpin" and o["node"] == "Environment"]
        self.assertEqual(len(pins), 1)
        self.assertIn("0.7 0.7 0.7", pins[0]["xml"])
        self.assertFalse([o for o in ops if o["op"] == "environment"])

    def test_overcast_renders_as_the_constant_zenith_colour(self):
        mat = item(31, "envMaterial", "", {"type": "overcast", "zenColor.R": 0.2,
                                           "zenColor.G": 0.3, "zenColor.B": 0.4}, links=[("parent", 6, 0)])
        ops = self._env_ops({"oc_environment": "TextureEnvironment"}, [mat])
        env = [o for o in ops if o["op"] == "environment"][0]
        self.assertEqual(env["color"], [0.2, 0.3, 0.4])
        self.assertNotIn("osl", env)
