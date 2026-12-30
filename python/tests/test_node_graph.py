# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""The node catalog (node_catalog.py) and node graph format 2 (node_graph.py)."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from octane_bridge import materials, node_catalog as nc, node_graph as ng  # noqa: E402

# What the service writes, shortened: two textures, a value and a material.
CATALOG_DOC = {
    "gen": 4, "service": "0.8.40", "octane": "OctaneRender 2027.1",
    "nodes": [
        {"nt": "NT_MAT_UNIVERSAL", "name": "Universal material", "output": "PT_MATERIAL",
         "pins": [{"name": "albedo", "label": "Albedo", "type": "PT_TEXTURE", "node": "NT_TEX_RGB"},
                  {"name": "roughness", "label": "Roughness", "type": "PT_TEXTURE"},
                  {"name": "emission", "label": "Emission", "type": "PT_EMISSION"}]},
        {"nt": "NT_TEX_IMAGE", "name": "RGB image", "output": "PT_TEXTURE",
         "pins": [{"name": "power", "type": "PT_TEXTURE"},
                  {"name": "gamma", "type": "PT_FLOAT", "dims": 1, "default": 2.2},
                  {"name": "transform", "type": "PT_TRANSFORM"}]},
        {"nt": "NT_TEX_MULTIPLY", "name": "multiply", "output": "PT_TEXTURE",
         "pins": [{"name": "texture1", "type": "PT_TEXTURE"}, {"name": "texture2", "type": "PT_TEXTURE"}]},
        {"nt": "NT_FLOAT", "name": "Float value", "output": "PT_FLOAT",
         "pins": [{"name": "value", "type": "PT_FLOAT", "dims": 3, "default": [0, 0, 0]}]},
        {"nt": "NT_EMIS_BLACKBODY", "name": "Blackbody emission", "output": "PT_EMISSION", "pins": []},
        {"nt": "NT_LINKER", "name": "link", "linker": True, "output": "PT_TEXTURE", "pins": []},
    ],
    "failed": ["NT_SOMETHING"],
}


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.cat = nc.normalize(CATALOG_DOC)

    def test_types_and_families(self):
        self.assertNotIn("NT_LINKER", self.cat)
        mat = self.cat["NT_MAT_UNIVERSAL"]
        self.assertEqual(mat["output"], "octane.material")
        self.assertEqual(mat["family"], "Material layer")
        self.assertEqual([p["type"] for p in mat["inputs"]],
                         ["octane.texture", "octane.texture", "octane.emission"])
        self.assertEqual(self.cat["NT_TEX_IMAGE"]["family"], "Input")
        self.assertEqual(self.cat["NT_TEX_MULTIPLY"]["family"], "Math")
        self.assertEqual(self.cat["NT_TEX_IMAGE"]["inputs"][1]["type"], "number")
        self.assertEqual(self.cat["NT_FLOAT"]["inputs"][0]["type"], "vector3")
        self.assertEqual(self.cat["NT_TEX_IMAGE"]["inputs"][1]["default"], 2.2)
        self.assertEqual(self.cat["NT_TEX_IMAGE"]["label"], "RGB image")
        for kind in self.cat.values():
            self.assertIn(kind["family"], nc.FAMILIES)

    def test_wiring_rules(self):
        self.assertTrue(nc.can_wire("octane.texture", "octane.texture"))
        self.assertTrue(nc.can_wire("number", "octane.texture"))
        self.assertTrue(nc.can_wire("integer", "number"))
        self.assertTrue(nc.can_wire("vector3", "color3"))
        self.assertFalse(nc.can_wire("octane.emission", "octane.texture"))
        self.assertFalse(nc.can_wire("octane.texture", "number"))

    def test_read(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(nc.read(d), (None, None))
            with open(os.path.join(d, nc.FILE), "w") as f:
                json.dump(CATALOG_DOC, f)
            doc, mtime = nc.read(d)
            self.assertEqual(doc["gen"], 4)
            self.assertIsNotNone(mtime)
        self.assertEqual(nc.op(5), {"op": "nodecatalog", "gen": 5})


TREE = {"cm": "Universalmat", "nt": "NT_MAT_UNIVERSAL", "values": {"roughness": 0.2},
        "links": {"albedo": {"cm": "Imagetexture", "nt": "NT_TEX_IMAGE",
                             "values": {"filename": "wood.png"}, "links": {}}}}


class GraphTests(unittest.TestCase):
    def test_tree_round_trip(self):
        g = ng.from_tree(TREE)
        self.assertEqual(g["version"], 2)
        self.assertEqual(len(g["nodes"]), 2)
        self.assertEqual(g["wires"], [{"from": "n2", "to": "n1", "pin": "albedo"}])
        self.assertEqual(g["nodes"]["n2"]["pos"], [-ng.COLUMN, 0.0])
        self.assertEqual(ng.to_tree(g), TREE)
        self.assertEqual(ng.parse(json.dumps(TREE)), g)
        self.assertEqual(ng.parse(ng.dumps(g)), g)
        self.assertIsNone(ng.parse("not json"))
        self.assertIsNone(ng.parse("[]"))

    def test_shared_node_feeds_two_pins(self):
        g = {"version": 2, "output": "m",
             "nodes": {"m": {"nt": "NT_MAT_UNIVERSAL"}, "t": {"nt": "NT_TEX_IMAGE"}},
             "wires": [{"from": "t", "to": "m", "pin": "albedo"},
                       {"from": "t", "to": "m", "pin": "roughness"}]}
        self.assertEqual(ng.problems(g), [])
        tree = ng.to_tree(g)
        self.assertEqual(sorted(tree["links"]), ["albedo", "roughness"])

    def test_problems(self):
        cat = nc.normalize(CATALOG_DOC)
        g = {"version": 2, "output": "m",
             "nodes": {"m": {"nt": "NT_MAT_UNIVERSAL"}, "e": {"nt": "NT_EMIS_BLACKBODY"},
                       "x": {"nt": "NT_NOT_HERE"}},
             "wires": [{"from": "e", "to": "m", "pin": "albedo"},
                       {"from": "e", "to": "m", "pin": "albedo"},
                       {"from": "e", "to": "m", "pin": "nope"},
                       {"from": "gone", "to": "m", "pin": "roughness"}]}
        lines = ng.problems(g, cat)
        self.assertIn("m.albedo has two wires", lines)
        self.assertTrue(any("can't drive" in x for x in lines))
        self.assertTrue(any("has no pin nope" in x for x in lines))
        self.assertTrue(any("isn't there" in x for x in lines))
        self.assertTrue(any("NT_NOT_HERE" in x for x in lines))

    def test_loop_refused(self):
        g = {"version": 2, "output": "a",
             "nodes": {"a": {"nt": "NT_TEX_MULTIPLY"}, "b": {"nt": "NT_TEX_MULTIPLY"}},
             "wires": [{"from": "b", "to": "a", "pin": "texture1"},
                       {"from": "a", "to": "b", "pin": "texture1"}]}
        self.assertTrue(any("loop" in x for x in ng.problems(g)))
        self.assertIn("no output node", ng.problems({"version": 2, "nodes": {}}))


class MaterialTests(unittest.TestCase):
    def _layer(self, text):
        return {"kit": materials.KIT, "kind": "%s.nodes" % materials.KIT, "values": {"tree": text}}

    def test_format_2_is_sent_as_tree(self):
        g = ng.from_tree(TREE)
        op = materials.material_op("Wood", {}, self._layer(ng.dumps(g)))
        self.assertEqual(op["kind"], "tree")
        self.assertEqual(op["tree"], TREE)

    def test_broken_format_2_sends_nothing(self):
        g = ng.from_tree(TREE)
        g["output"] = "missing"
        self.assertIsNone(materials.material_op("Wood", {}, self._layer(ng.dumps(g))))


if __name__ == "__main__":
    unittest.main()
