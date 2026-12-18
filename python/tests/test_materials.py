# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Leonard Billeke
import json
import os
import sys
import tomllib
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from octane_bridge import Sync, materials  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..", "..")


def layer(kind, **values):
    return {"name": "x", "kit": "octane_bridge", "kind": "octane_bridge." + kind,
            "version": 1, "values": values, "enabled": True, "opacity": 1.0}


class NoFiles:
    def find(self, path):
        return path or None


class KitMaterialTests(unittest.TestCase):
    def test_kit_toml_matches_the_kinds(self):
        with open(os.path.join(ROOT, "kit.toml"), "rb") as f:
            doc = tomllib.load(f)
        self.assertEqual(doc["kit"]["api_version"], 3)
        by = {m["name"]: m for m in doc["material"]}
        self.assertEqual(set(by), set(materials.KINDS) | set(materials.NODE_KINDS))
        for name, spec in list(materials.KINDS.items()) + list(materials.NODE_KINDS.items()):
            self.assertEqual([f["key"] for f in by[name].get("field", [])],
                             [f["key"] for f in spec["fields"]], name)
        with open(os.path.join(ROOT, "kit.toml")) as f:
            text = f.read()
        self.assertIn(materials.manifest_tables().rstrip(), text,
                      "run python3 -m octane_bridge.materials in python/")

    def test_universal_values_go_out_as_octane_numbers(self):
        op = materials.material_op("Body", {"albedo": [0.7, 0.7, 0.7]},
                                   layer("universal", brdf=3, coating=0.5, color=[0.2, 0.7, 0.7]), NoFiles())
        self.assertEqual(op["kind"], "universal")
        self.assertEqual(op["nt"], "NT_MAT_UNIVERSAL")
        self.assertEqual(op["colorPin"], "albedo")
        self.assertEqual(op["values"]["brdf"], 6)          # GGX (energy preserving)
        self.assertEqual(op["values"]["coating"], 0.5)
        self.assertEqual(op["values"]["ior"], 1.5)          # the default
        self.assertIs(op["values"]["smooth"], True)
        self.assertEqual(op["albedo"], [0.2, 0.7, 0.7])
        self.assertNotIn("color", op["values"])
        old = materials.material_op("Body", {"albedo": [0.7, 0.7, 0.7]},
                                    layer("universal", color_r=0.2), NoFiles())
        self.assertEqual(old["albedo"], [0.2, 0.7, 0.7], "layers from before the colour field")

    def test_layers_above_feed_the_pins(self):
        mat = {"albedo": [0.1, 0.2, 0.3], "albedo_tex": "/a.png", "roughness_tex": "/r.png",
               "bump_tex": "/b.png"}
        op = materials.material_op("Body", mat, layer("glossy"), NoFiles())
        self.assertEqual(op["nt"], "NT_MAT_GLOSSY")
        self.assertEqual(op["colorPin"], "diffuse")
        self.assertEqual(op["albedo"], [0.1, 0.2, 0.3])     # a colour layer above
        self.assertEqual(op["albedoTex"], "/a.png")
        self.assertEqual(op["roughnessTex"], "/r.png")
        self.assertEqual(op["bumpTex"], "/b.png")
        self.assertNotIn("roughness", op["values"])

    def test_stacks_on_metallic_specular_opacity_and_bump_feed_those_pins(self):
        mat = {"albedo": [0.7, 0.7, 0.7], "metallic_osl": "shader m() {}",
               "specular_osl": "shader s() {}", "opacity_osl": "shader o() {}",
               "bump_osl": "shader b() {}"}
        op = materials.material_op("Body", mat, layer("universal", metallic=0.3), NoFiles())
        self.assertEqual(op["metallicOsl"], "shader m() {}")
        self.assertEqual(op["bumpOsl"], "shader b() {}")
        for pin in ("metallic", "specular", "opacity"):
            self.assertNotIn(pin, op["values"], pin)

    def test_specular_colour_is_transmission(self):
        op = materials.material_op("Glass", {"albedo": [1.0, 1.0, 1.0]}, layer("specular"), NoFiles())
        self.assertEqual(op["nt"], "NT_MAT_SPECULAR")
        self.assertEqual(op["colorPin"], "transmission")
        self.assertEqual(op["values"]["hasCaustics"], True)

    def test_node_tree_material(self):
        tree = {"cm": "Diffusemat", "nt": "NT_MAT_DIFFUSE", "values": {"roughness": 0.3}, "links": {}}
        op = materials.material_op("A", {}, layer("nodes", tree=json.dumps(tree)), NoFiles())
        self.assertEqual(op["kind"], "tree")
        self.assertEqual(op["tree"], tree)
        self.assertIsNone(materials.material_op("A", {}, layer("nodes", tree="nope"), NoFiles()))

    def test_other_kits_are_left_alone(self):
        other = dict(layer("universal"), kit="studio", kind="studio.universal")
        self.assertIsNone(materials.material_op("A", {}, other, NoFiles()))

    def test_sync_uses_the_kit_layer(self):
        s = Sync(None)
        snap = {"render": {}, "materials": {"Body": {"albedo": [0.7, 0.7, 0.7], "kit_layer": 9}},
                "kit_layers": {"9": layer("metallic", roughness=0.4)}, "meshes": []}
        out = s.collect(snap)
        mats = [o for o in out if o["op"] == "material"]
        self.assertEqual(len(mats), 1)
        self.assertEqual(mats[0]["nt"], "NT_MAT_METAL")
        self.assertAlmostEqual(mats[0]["values"]["roughness"], 0.4)
        # without the layer, Operandi's own material again
        snap["materials"]["Body"].pop("kit_layer")
        mats = [o for o in s.collect(snap) if o["op"] == "material"]
        self.assertEqual(len(mats), 1)
        self.assertNotIn("nt", mats[0])



def wired(kind, links, **values):
    out = layer(kind, **values)
    out["links"] = links
    return out


class KitNodeTests(unittest.TestCase):
    """Octane nodes on Operandi's material board (#1412)."""

    def test_node_kinds_declare_a_texture_output_and_ports(self):
        with open(os.path.join(ROOT, "kit.toml"), "rb") as f:
            doc = tomllib.load(f)
        by = {m["name"]: m for m in doc["material"]}
        for name in materials.NODE_KINDS:
            self.assertEqual(by[name]["output"], "octane_bridge.texture", name)
            self.assertNotIn("color", by[name], "a node kind has no stand-in colour")
        ports = {f["key"]: f.get("port") for f in by["universal"]["field"]}
        self.assertEqual(ports["color"], "octane_bridge.texture")
        self.assertEqual(ports["roughness"], "octane_bridge.texture")
        self.assertIsNone(ports["brdf"], "a choice is no texture pin")
        mix = {f["key"]: f.get("port") for f in by["mixTexture"]["field"]}
        self.assertEqual(set(mix.values()), {"octane_bridge.texture"})
        paths = [m["path"] for m in doc["menu"]]
        self.assertIn("Octane/Add Node/Image Texture", paths)

    def test_a_wired_material_goes_out_as_a_node_tree(self):
        layers = {
            "10": wired("universal", {"color": "11", "roughness": "12"}, roughness=0.3),
            "11": wired("mixTexture", {"texture2": "13"}, amount=0.25),
            "12": layer("floatValue", value=0.8),
            "13": layer("imageTexture", filename="/maps/wood.png"),
        }
        op = materials.material_op("Wood", {"albedo": [0.7, 0.7, 0.7]}, layers["10"],
                                   NoFiles(), layers)
        self.assertEqual(op["kind"], "tree")
        tree = op["tree"]
        self.assertEqual(tree["nt"], "NT_MAT_UNIVERSAL")
        self.assertEqual(set(tree["links"]), {"albedo", "roughness"})
        self.assertNotIn("albedo", tree["values"], "the wire wins over the value")
        self.assertNotIn("roughness", tree["values"])
        self.assertEqual(tree["values"]["metallic"], 0.0, "unwired pins keep their values")
        mix = tree["links"]["albedo"]
        self.assertEqual((mix["nt"], mix["values"]["amount"]), ("NT_TEX_MIX", 0.25))
        self.assertEqual(mix["links"]["texture2"]["values"]["filename"], "/maps/wood.png")
        self.assertEqual(tree["links"]["roughness"]["values"]["value"], 0.8)
        self.assertTrue(op["sig"])

    def test_without_wires_or_layers_the_material_is_unchanged(self):
        plain = materials.material_op("A", {}, layer("universal"), NoFiles())
        self.assertEqual(plain["kind"], "universal")
        lone = wired("universal", {"color": "99"})
        op = materials.material_op("A", {}, lone, NoFiles(), {"98": lone})
        self.assertEqual(op["kind"], "universal", "a wire from a missing node is dropped")

    def test_switched_off_and_looping_nodes_are_left_out(self):
        layers = {
            "1": wired("universal", {"color": "2"}),
            "2": wired("invertTexture", {"texture": "3"}),
            "3": wired("invertTexture", {"texture": "2"}),
        }
        tree = materials.material_op("A", {}, layers["1"], NoFiles(), layers)["tree"]
        inner = tree["links"]["albedo"]["links"]["texture"]
        self.assertNotIn("texture", inner["links"], "the loop stops")
        layers["2"]["enabled"] = False
        op = materials.material_op("A", {}, layers["1"], NoFiles(), layers)
        self.assertEqual(op["kind"], "universal")

    def test_sync_hands_the_wires_over(self):
        sync = Sync(None)
        snap = {"render": {}, "meshes": [], "materials": {"Wood": {"kit_layer": 10}},
                "kit_layers": {"10": wired("diffuse", {"color": "11"}),
                               "11": layer("rgbColor", value=[0.1, 0.2, 0.3])}}
        ops_ = [o for o in sync.collect(snap) if o.get("op") == "material"]
        self.assertEqual(ops_[0]["kind"], "tree")
        self.assertEqual(ops_[0]["tree"]["links"]["diffuse"]["values"]["value"], [0.1, 0.2, 0.3])

if __name__ == "__main__":
    unittest.main()
