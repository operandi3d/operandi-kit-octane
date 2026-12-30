# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from octane_bridge import convert, plugin  # noqa: E402
from tests.test_plugin import item, scene_records  # noqa: E402


class ConvertTests(unittest.TestCase):
    def test_plain_materials_become_typed_layers(self):
        made, skipped = convert.plan(plugin.PluginScene({"items": scene_records()["items"]}))
        self.assertEqual([(m["tag"], m["kind"]) for m in made],
                         [("Paper", "universal"), ("Paper", "diffuse")])
        top = made[0]["values"]
        self.assertEqual(top["brdf"], 2)                 # GGX is the third choice
        self.assertEqual(top["roughness"], 0.25)
        # the RGB Spectrum node on albedo is a plain colour
        self.assertEqual(top["color"], [0.8, 0.2, 0.1])
        self.assertEqual([s["label"] for s in skipped], ["part"])

    def test_textured_material_keeps_its_tree(self):
        items = [
            item(2, "mask", "M", {"ptag": "Wood"}, links=[("parent", 1, 0)]),
            item(3, "material.octaneRenderer", "wood", {}, links=[("parent", 2, 0)]),
            item(4, "cmOctaneUniversalmat", "Wood", {"roughness": 0.4},
                 channel_links=[("output", 3, "oc_materialnode")]),
            item(5, "cmOctaneImagetexture", "Img", {"power": 1.0},
                 channel_links=[("output", 4, "albedo")]),
        ]
        made, _ = convert.plan(plugin.PluginScene({"items": items}))
        self.assertEqual(made[0]["kind"], "nodes")
        tree = json.loads(made[0]["values"]["tree"])
        self.assertEqual(tree["cm"], "Universalmat")
        self.assertIn("albedo", tree["links"])
        self.assertIn("converted: 1 Octane Node Tree", convert.summary(made, []))


if __name__ == "__main__":
    unittest.main()
