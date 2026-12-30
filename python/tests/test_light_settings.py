# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Octane's settings of Operandi's lights (light_settings.py) and the
Octane Light panel's command."""
import os
import sys
import tempfile
import tomllib
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from octane_bridge import light_settings, ops  # noqa: E402

KIT = os.path.join(os.path.dirname(__file__), "..", "..", "kit.toml")
WORLD = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]


class LightSettingsTest(unittest.TestCase):
    def test_every_field_is_a_panel_field_and_an_argument(self):
        with open(KIT, "rb") as f:
            kit = tomllib.load(f)
        panel = next(p for p in kit["panel"] if p["id"] == "light")
        fields = {f["key"]: f for f in panel["field"]}
        args = next(c for c in kit["python"]["command"] if c["name"] == "light")["args"]
        for key, _label, kind, default, _chan, _section in light_settings.FIELDS:
            self.assertIn(key, args)
            self.assertEqual((fields[key]["kind"], fields[key]["default"]), (kind, default), key)

    def test_an_area_light_becomes_octanes_quad_light(self):
        e = ops.light_entry({"id": 4, "kind": "area", "world": WORLD, "width": 2.0, "height": 1.0})
        self.assertEqual(e["kind"], "QUAD")
        light_settings.apply(e, "area", {"analyticLight": False, "cameraVisible": True, "lightPassId": 3,
                                         "surfaceBrightness": True})
        self.assertEqual(e["kind"], "QUADLIGHT")
        self.assertTrue(e["layer"]["camera_visibility"])
        self.assertEqual(e["emission"]["lightPassId"], 3)
        self.assertIs(e["emission"]["surfaceBrightness"], True)

    def test_toon_and_unset_values(self):
        e = ops.light_entry({"id": 5, "kind": "point", "world": WORLD})
        light_settings.apply(e, "point", {"toonLight": True})
        self.assertEqual(e["kind"], "TOONPOINT")
        # a spot without "Octane Light" stays (the plug-in's rule is for its own lights)
        e = ops.light_entry({"id": 6, "kind": "spot", "world": WORLD, "shadows": False})
        light_settings.apply(e, "spot", {"barnDoors": True})
        self.assertEqual(e["kind"], "VOLSPOT")
        self.assertIs(e["spot"]["enableBarnDoors"], True)
        self.assertIs(e["emission"]["castShadows"], False, "Operandi's own where unset")

    def test_each_kind_shows_its_own_settings(self):
        self.assertIn("analyticLight", light_settings.hidden("directional"))
        self.assertNotIn("toonLight", light_settings.hidden("directional"))
        self.assertNotIn("analyticLight", light_settings.hidden("area"))
        self.assertIn("barnDoors", light_settings.hidden("area"))
        self.assertEqual([k for k in light_settings.hidden("spot") if k.startswith("barn")], [])
        self.assertNotIn("lightPassId", light_settings.hidden("spot"))

    def test_apply_keeps_only_what_was_set(self):
        vals = light_settings.parse({"analyticLight": "false", "castShadows": "true", "lightPassId": "2",
                                     "other": "x"})
        self.assertEqual(light_settings.keep({}, vals), {"analyticLight": False, "lightPassId": 2})
        self.assertEqual(light_settings.keep({"castShadows": False}, {"castShadows": True}),
                         {"castShadows": True})
        self.assertEqual(light_settings.decode(light_settings.encode({"analyticLight": False, "x": 1})),
                         {"analyticLight": False})
        # kept by kit 0.5.7, before the switch was "Analytic Light"
        self.assertEqual(light_settings.decode('{"octaneLight": true}'), {"analyticLight": False})
        with self.assertRaises(ValueError):
            light_settings.parse({"lightPassId": "many"})


class LightCommandTest(unittest.TestCase):
    def setUp(self):
        self.tags, self.panel = {}, {}
        fake = types.ModuleType("operandi")
        fake.CommandError = type("CommandError", (Exception,), {})
        fake.panel_set = lambda panel, key, value: self.panel.__setitem__(key, value)
        fake.items = lambda tag=None, value=None: (
            [{"id": 4, "name": "Key", "selected": True}, {"id": 9, "name": "Cube", "selected": False}]
            if tag is None else [{"id": i} for (i, k) in self.tags if k == tag])
        fake.tag = lambda item, kind: self.tags.get((item, kind), "")
        fake.set_tag = lambda item, kind, value: self.tags.__setitem__((item, kind), value)
        fake.run = lambda *a, **k: True
        self._old = sys.modules.get("operandi")
        sys.modules["operandi"] = fake
        import octane_bridge as kit
        from octane_bridge import Exchange, Live
        self.kit = kit
        self.tmp = tempfile.TemporaryDirectory()
        kit._live = Live(None, Exchange(self.tmp.name))
        kit._live.full = {"lights": [{"id": 4, "kind": "area", "world": WORLD}]}
        kit._light_panel["id"] = None

    def tearDown(self):
        self.kit._live = None
        if self._old is None:
            sys.modules.pop("operandi", None)
        else:
            sys.modules["operandi"] = self._old
        self.tmp.cleanup()

    def test_apply_keeps_the_values_in_the_light_and_sends_them(self):
        kit = self.kit
        kit.light("apply", analyticLight="false", castShadows="true", cameraVisible="false")
        self.assertEqual(light_settings.decode(self.tags[(4, "octaneLight")]), {"analyticLight": False})
        self.assertEqual(kit._live.sync.light_values, {"4": {"analyticLight": False}})
        self.assertIn("Octane Quad / Sphere Light) off", self.panel["status"])
        out = []
        kit._live.sync._lights_op({"lights": kit._live.full["lights"]}, out)
        self.assertEqual(out[0]["items"][0]["kind"], "QUADLIGHT")
        # a new live link reads the tags back
        kit._live.sync.light_values = {}
        kit._load_light_values(kit._live)
        self.assertEqual(kit._live.sync.light_values, {"4": {"analyticLight": False}})
        kit.light("reset")
        self.assertEqual(self.tags[(4, "octaneLight")], "")
        self.assertEqual(kit._live.sync.light_values, {})


if __name__ == "__main__":
    unittest.main()
