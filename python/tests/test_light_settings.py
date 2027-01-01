# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Octane's settings of Operandi's lights (light_settings.py): the rows in
Properties > Octane, their channels and the light command."""
import math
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
    def test_every_field_is_a_row_with_its_channel_and_an_argument(self):
        with open(KIT, "rb") as f:
            kit = tomllib.load(f)
        rows = {f["channel"]: (p["label"], f) for p in kit["properties"] if p["target"] == "item:light"
                for f in p.get("field", [])}
        args = next(c for c in kit["python"]["command"] if c["name"] == "light")["args"]
        fields = [f for f in light_settings.FIELDS if f[0] not in light_settings.OWN]
        self.assertEqual(sorted(rows), sorted(light_settings.PREFIX + f[0] for f in fields))
        for key, label, _kind, _default, _chan, section in fields:
            self.assertIn(key, args)
            where, row = rows[light_settings.PREFIX + key]
            kind, default, low, high = light_settings.row(key)
            self.assertEqual((where, row["label"], row["kind"], row["default"], row.get("min"), row.get("max")),
                             (section, label, kind, default, low, high), key)
            self.assertIs(row["create"], True)
            self.assertEqual(tuple(row.get("light_kinds", ())), light_settings.FOR_KINDS.get(key, ()), key)

    def test_channels_give_the_values(self):
        got = light_settings.from_channels({
            "octane.analyticLight": 0.0, "octane.lightPassId": 3.0, "octane.spreadAngle": math.pi / 2,
            "octane.generalVisibility": 0.5, "octane.other": 1.0, "toy.toonLight": 1.0,
            "octane.throwDistance": "far"})
        self.assertEqual({k: round(v, 9) for k, v in got.items()},
                         {"analyticLight": False, "lightPassId": 3, "spreadAngle": 90.0, "generalVisibility": 0.5})
        self.assertEqual(light_settings.values_of({}, {"lightPassId": 2}), {"lightPassId": 2})
        self.assertEqual(light_settings.values_of({"user_channels": {"octane.lightPassId": 4}}, {"lightPassId": 2}),
                         {"lightPassId": 4}, "the channel is newer than an older kit's tag")

    def test_the_lines_that_make_channels(self):
        lines = light_settings.channel_lines(4, {"spreadAngle": 90.0, "castShadows": False, "lightPassId": 33},
                                             there={"octane.lightPassId"})
        self.assertEqual([n.rsplit(".", 1)[1] for n, _ in lines],
                         ["userChannelSet", "userChannelAdd", "userChannelSet"])
        self.assertEqual(lines[0][1]["value"], 20.0, "within the row's range")
        self.assertEqual(lines[1][1]["type"], "angle")
        self.assertAlmostEqual(lines[2][1]["value"], math.pi / 2)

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

    def test_settings_that_change_the_power(self):
        light = {"id": 6, "kind": "spot", "world": WORLD, "intensity": 7.0}
        plain = ops.light_entry(light)["emission"]["power"]
        e = ops.light_entry(light)
        light_settings.apply(e, "spot", {"lightPassId": 2}, light)
        self.assertEqual((e["kind"], e["emission"]["power"]), ("SPOT", plain))
        light_settings.apply(e, "spot", {"throwDistance": 1.0}, light)
        self.assertAlmostEqual(e["emission"]["power"], plain / ops.VOLUME_SPOT_GAIN)
        far = ops.light_entry(dict(light, cone_angle=60.0))
        light_settings.apply(far, "spot", {"throwDistance": 5.0}, light)
        self.assertAlmostEqual(far["spot"]["coneWidth"], 5.0 * math.tan(math.radians(30.0)))
        area = {"id": 4, "kind": "area", "world": WORLD, "intensity": 7.0, "width": 2.0}
        e = ops.light_entry(area)
        light_settings.apply(e, "area", {"surfaceBrightness": True}, area)
        self.assertEqual(e["emission"]["power"], 7.0, "the surface's own radiance")
        point = {"id": 5, "kind": "point", "world": WORLD, "intensity": 7.0, "radius": 0.1}
        e = ops.light_entry(point)
        light_settings.apply(e, "point", {"surfaceBrightness": True}, point)
        self.assertAlmostEqual(e["emission"]["power"], 7.0 / (math.pi * 0.01))
        e = ops.light_entry(point)
        light_settings.apply(e, "point", {"toonLight": True}, point)
        self.assertEqual(e["emission"]["power"], 7.0)

    def test_text_becomes_values(self):
        vals = light_settings.parse({"analyticLight": "false", "lightPassId": "2", "other": "x"})
        self.assertEqual(vals, {"analyticLight": False, "lightPassId": 2})
        self.assertEqual(light_settings.decode(light_settings.encode({"analyticLight": False, "x": 1})),
                         {"analyticLight": False})
        # kept by kit 0.5.7, before the switch was "Analytic Light"
        self.assertEqual(light_settings.decode('{"octaneLight": true}'), {"analyticLight": False})
        with self.assertRaises(ValueError):
            light_settings.parse({"lightPassId": "many"})


class LightCommandTest(unittest.TestCase):
    def setUp(self):
        self.tags, self.channels, self.ran = {}, {}, []
        self.selected = {4}
        fake = types.ModuleType("operandi")
        fake.CommandError = type("CommandError", (Exception,), {})
        fake.items = lambda tag=None, value=None: (
            [{"id": 4, "name": "Key", "kind": "light", "selected": 4 in self.selected},
             {"id": 5, "name": "Fill", "kind": "light", "selected": 5 in self.selected},
             {"id": 9, "name": "Cube", "kind": "mesh", "selected": 9 in self.selected}]
            if tag is None else [{"id": i} for (i, k), v in self.tags.items() if k == tag and v])
        fake.tag = lambda item, kind: self.tags.get((item, kind), "")
        fake.set_tag = lambda item, kind, value: self.tags.__setitem__((item, kind), value)
        fake.query = lambda name, channels="": [
            {"channel": c, "value": self.channels.get((int(c.split(":")[0]), c.split(":")[1]))}
            for c in channels.split(",")]
        fake.run = self.run_line
        self._old = sys.modules.get("operandi")
        sys.modules["operandi"] = fake
        import octane_bridge as kit
        from octane_bridge import Exchange, Live
        self.kit = kit
        self.tmp = tempfile.TemporaryDirectory()
        kit._live = Live(None, Exchange(self.tmp.name))
        kit._tags_moved.clear()

    def run_line(self, line, check=True, **args):
        self.ran.append(line)
        key = (args.get("item"), args.get("name"))
        if line.endswith("userChannelAdd"):
            self.assertNotIn(key, self.channels)
            self.channels[key] = args["default"]
        elif line.endswith("userChannelSet"):
            self.assertIn(key, self.channels)
            self.channels[key] = args["value"]
        elif line.endswith("userChannelRemove"):
            del self.channels[key]
        return True

    def tearDown(self):
        self.kit._live = None
        self.kit._item_tags_at[0] = 0.0
        if self._old is None:
            sys.modules.pop("operandi", None)
        else:
            sys.modules["operandi"] = self._old
        self.tmp.cleanup()

    def entry(self, kind="area", item=4):
        light = {"id": item, "kind": kind, "world": WORLD,
                 "user_channels": {n: v for (i, n), v in self.channels.items() if i == item}}
        out = []
        self.kit._live.sync.sent = {}
        self.kit._live.sync._lights_op({"lights": [light]}, out)
        return out[0]["items"][0]

    def test_a_channel_reaches_octane(self):
        self.assertEqual(self.entry()["kind"], "QUAD")
        self.kit.light("apply", analyticLight="false")
        self.assertEqual(self.channels, {(4, "octane.analyticLight"): 0.0})
        self.assertEqual(self.entry()["kind"], "QUADLIGHT")

    def test_every_selected_light_and_reset(self):
        self.selected = {4, 5, 9}
        self.kit.light("apply", samplingRate="2")
        self.kit.light("apply", samplingRate="3")
        self.assertEqual(self.channels, {(4, "octane.samplingRate"): 3.0, (5, "octane.samplingRate"): 3.0})
        self.tags[(4, "octaneLight")] = '{"castShadows": false}'
        self.kit.light("reset")
        self.assertEqual((self.channels, self.tags[(4, "octaneLight")]), ({}, ""))
        for values in ({"castShadows": "false"}, {"samplingRate": "x"}):
            with self.assertRaises(sys.modules["operandi"].CommandError):
                self.kit.light("apply", **values)

    def test_a_transforms_snapshot_keeps_the_channels(self):
        # it has none: the light would turn back into Octane's default twice a second
        from octane_bridge.live import merge_transforms
        full = {"lights": [{"id": 4, "world": 1, "user_channels": {"octane.analyticLight": 0.0}}, {"id": 5}]}
        snap = merge_transforms(full, {"lights": [{"id": 4, "world": 2}, {"id": 5}]})
        self.assertEqual(snap["lights"], [{"id": 4, "world": 2, "user_channels": {"octane.analyticLight": 0.0}},
                                          {"id": 5}])

    def test_full_general_visibility_can_be_set_on_a_hidden_sphere(self):
        self.assertEqual(self.entry("point")["layer"]["general_visibility"], 0.0)
        self.kit.light("apply", generalVisibility="1")
        self.assertEqual(self.entry("point")["layer"]["general_visibility"], 1.0)

    def test_an_older_kits_tag_becomes_channels_once(self):
        kit, link = self.kit, self.kit._live
        tag = (4, "octaneLight")
        self.tags[tag] = old = '{"analyticLight": false, "castShadows": false, "spreadAngle": 90.0}'
        kit._follow_item_tags(link, now=1e12)
        self.assertEqual({n: round(v, 6) for (_i, n), v in self.channels.items()},
                         {"octane.analyticLight": 0.0, "octane.spreadAngle": round(math.pi / 2, 6)})
        self.assertEqual(light_settings.decode(self.tags[tag]), {"castShadows": False}, "it has no channel")
        self.assertIs(self.entry()["emission"]["castShadows"], False)
        # undone: the tag counts again and isn't moved a second time
        self.channels.clear()
        self.tags[tag] = old
        kit._follow_item_tags(link, now=2e12)
        self.assertEqual(self.channels, {})
        self.assertEqual(self.entry()["kind"], "QUADLIGHT")

    def test_another_scenes_light_doesnt_take_on_kept_values(self):
        kit = self.kit
        self.tags[(4, "octaneLight")] = '{"castShadows": false}'
        kit._follow_item_tags(kit._live, now=1e12)
        self.assertEqual(kit._live.sync.light_values, {"4": {"castShadows": False}})
        self.tags.clear()       # a new scene, its light has the same number
        kit._follow_item_tags(kit._live, now=2e12)
        self.assertEqual(kit._live.sync.light_values, {})


if __name__ == "__main__":
    unittest.main()
