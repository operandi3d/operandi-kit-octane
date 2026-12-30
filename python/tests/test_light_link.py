# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Light linking (light_link.py) and the Light Linking panel's command."""
import os
import sys
import tempfile
import tomllib
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from octane_bridge import Exchange, light_link  # noqa: E402
from octane_bridge.sync import Sync  # noqa: E402

KIT = os.path.join(os.path.dirname(__file__), "..", "..", "kit.toml")


class LightLinkTest(unittest.TestCase):
    def test_the_mask_has_octanes_bits(self):
        self.assertEqual(light_link.ALL, 4194303)     # Octane's default lightPassMask
        self.assertEqual(light_link.parse({}), light_link.ALL)
        mask = light_link.parse({"sun": "false", "pass1": "off", "pass20": "true"})
        self.assertEqual(mask, light_link.ALL & ~1 & ~(1 << 2))
        self.assertFalse(light_link.switches(mask)["sun"])
        self.assertTrue(light_link.switches(mask)["environment"])
        self.assertEqual(light_link.decode(light_link.encode(mask)), mask)
        self.assertEqual(light_link.encode(light_link.ALL), "")
        self.assertIsNone(light_link.decode(""))
        self.assertEqual(light_link.describe(mask), "not lit by Sunlight, Light Pass 1")
        with self.assertRaises(ValueError):
            light_link.parse({"sun": "maybe"})

    def test_every_field_is_a_panel_field_and_an_argument(self):
        with open(KIT, "rb") as f:
            kit = tomllib.load(f)
        panel = next(p for p in kit["panel"] if p["id"] == "linking")
        self.assertEqual([f["key"] for f in panel["field"]], list(light_link.KEYS))
        args = next(c for c in kit["python"]["command"] if c["name"] == "lightLink")["args"]
        self.assertEqual(args[1:], list(light_link.KEYS))

    def test_the_mask_goes_on_the_objects_layer(self):
        with tempfile.TemporaryDirectory() as tmp:
            sync = Sync(Exchange(tmp))
            sync.link_masks = {"7": 5}
            mesh = {"id": 7, "world": [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]],
                    "points": [[0, 0, 0], [1, 0, 0], [0, 1, 0]], "polygons": [[0, 1, 2]], "revision": 1}
            sent = sync.collect({"meshes": [mesh], "materials": {}})
            objects = next(o for o in sent if o["op"] == "objects")
            self.assertEqual(objects["items"][0]["layer"]["lightPassMask"], 5)
            sync.forget()
            self.assertEqual(sync.link_masks, {"7": 5})


class LightLinkCommandTest(unittest.TestCase):
    def setUp(self):
        self.tags, self.panel = {}, {}
        fake = types.ModuleType("operandi")
        fake.CommandError = type("CommandError", (Exception,), {})
        fake.panel_set = lambda panel, key, value: self.panel.__setitem__(key, value)
        fake.items = lambda tag=None, value=None: (
            [{"id": 4, "name": "Key", "selected": False}, {"id": 9, "name": "Cube", "selected": True},
             {"id": 10, "name": "Floor", "selected": True}]
            if tag is None else [{"id": i} for (i, k), v in self.tags.items() if k == tag and v])
        fake.tag = lambda item, kind: self.tags.get((item, kind), "")
        fake.set_tag = lambda item, kind, value: self.tags.__setitem__((item, kind), value)
        fake.run = lambda *a, **k: True
        self._old = sys.modules.get("operandi")
        sys.modules["operandi"] = fake
        import octane_bridge as kit
        from octane_bridge import Live
        self.kit = kit
        self.tmp = tempfile.TemporaryDirectory()
        kit._live = Live(None, Exchange(self.tmp.name))
        kit._live.full = {"meshes": [{"id": 9}, {"id": 10}], "lights": [{"id": 4}]}
        kit._link_panel["ids"] = None

    def tearDown(self):
        self.kit._live = None
        if self._old is None:
            sys.modules.pop("operandi", None)
        else:
            sys.modules["operandi"] = self._old
        self.tmp.cleanup()

    def test_apply_links_every_selected_object(self):
        kit = self.kit
        kit.lightLink("apply", environment="false", pass2="false")
        mask = light_link.ALL & ~(1 << 1) & ~(1 << 3)
        self.assertEqual(kit._live.sync.link_masks, {"9": mask, "10": mask})
        self.assertEqual(self.tags[(9, light_link.TAG)], str(mask))
        self.assertIn("(and 1 more)", self.panel["status"])
        self.assertFalse(self.panel["environment"])
        kit._live.sync.link_masks = {}
        kit._load_link_masks(kit._live)
        self.assertEqual(kit._live.sync.link_masks, {"9": mask, "10": mask})
        kit.lightLink("reset")
        self.assertEqual(kit._live.sync.link_masks, {})
        self.assertEqual(self.tags[(9, light_link.TAG)], "")


if __name__ == "__main__":
    unittest.main()
