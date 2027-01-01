# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
import json
import math
import os
import sys
import tomllib
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from octane_bridge import Sync, materials, node_kinds  # noqa: E402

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
        made = {**materials.KINDS, **materials.MODELS, **materials.NODE_KINDS}
        self.assertEqual(set(by), set(made))
        for name, spec in made.items():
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

    def test_images_in_a_stack_stand_upright(self):
        """Octane's texture() counts from the picture's bottom, and colours
        of 8-bit files need decoding: as for Operandi's own materials."""
        code = ('shader OperandiTexture(string img0 = "/a.png", output color c = 0) {\n'
                '  color t1 = texture(img0, t0[0], 1.0 - t0[1], "wrap", "periodic");\n  c = t1;\n}')
        for kind in ("glossy", "metallic"):
            op = materials.material_op("Body", {"albedo": [0.7, 0.7, 0.7], "albedo_osl": code,
                                                "roughness_osl": code}, layer(kind), NoFiles())
            self.assertIn("texture(img0, t0[0], t0[1]", op["albedoOsl"], kind)
            self.assertIn("op_srgb(t1[0])", op["albedoOsl"], kind)
            self.assertIn("texture(img0, t0[0], t0[1]", op["roughnessOsl"], kind)
            self.assertNotIn("op_srgb", op["roughnessOsl"], kind)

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



class ShadingModelTests(unittest.TestCase):
    """Octane's materials as Shading Models of an ordinary Material."""
    MAT = {"albedo": [0.5, 0.4, 0.3], "roughness": 0.3, "metallic": 1.0, "specular": 0.5,
           "opacity": 1.0, "ior": 1.45, "roughness_tex": "/r.png",
           "transmission": 0.5, "transmission_color": [1.0, 1.0, 1.0], "transmission_ior": 1.33,
           "emission_strength": 4.0, "emission_color": [1.0, 0.5, 0.0]}

    def op(self, kind, mat=None, **values):
        return materials.material_op("Body", self.MAT if mat is None else mat, layer(kind, **values),
                                     NoFiles())

    def test_the_materials_own_rows_and_textures_go_out(self):
        for name, spec in materials.MODELS.items():
            op = self.op(name, dict(self.MAT, transmission=0.0))
            self.assertEqual((op["op"], op["tag"]), ("material", "Body"), name)
            self.assertEqual(op["nt"], spec["nt"], name)
            self.assertEqual(op["colorPin"], spec["pin"], name)
            self.assertEqual(op["albedo"], [0.5, 0.4, 0.3], name)
            self.assertEqual(op["roughness"], 0.3, name)
            self.assertEqual(op["roughnessTex"], "/r.png", name)

    def test_the_models_fields_go_to_their_pins(self):
        op = self.op("universalModel", brdf=3, coating=0.5, octane_sheen=0.25)
        self.assertEqual(op["values"]["brdf"], 6)
        self.assertEqual(op["values"]["coating"], 0.5)
        self.assertEqual(op["values"]["sheen"], 0.25)
        self.assertNotIn("octane_sheen", op["values"])

    def test_glass_is_universals_and_goes_away_again(self):
        glass = self.op("universalModel")
        self.assertEqual(glass["transmission"], [0.5, 0.5, 0.5])
        self.assertIs(glass["values"]["fake_shadows"], True)
        self.assertNotIn("fakeShadows", glass)
        opaque = self.op("universalModel", {"albedo": [0.5, 0.4, 0.3], "ior": 1.45})
        self.assertEqual(opaque["transmission"], [0.0, 0.0, 0.0])
        self.assertIs(opaque["values"]["fake_shadows"], False)
        self.assertEqual(opaque["values"]["ior"], 1.45)
        for name in ("glossyModel", "specularModel", "metallicModel"):
            self.assertNotIn("transmission", self.op(name), name)

    def test_only_materials_with_an_emission_pin_glow(self):
        glow = {n for n in materials.MODELS if "emission" in self.op(n)}
        self.assertEqual(glow, {"universalModel", "diffuseModel"})

    def test_a_metals_index_is_its_own(self):
        values = self.op("metallicModel", ior=2.5)["values"]
        self.assertEqual(values["index"], 2.5)
        self.assertNotIn("ior", values)
        self.assertEqual(self.op("glossyModel")["values"]["ior"], 1.45)

    def sent(self, sync, **mat):
        """The Octane node type a sync sends for the material (None:
        Operandi's own), or "nothing"."""
        snap = {"render": {}, "materials": {"Body": dict({"albedo": [0.7, 0.7, 0.7]}, **mat)},
                "kit_layers": {"9": layer("glossyModel"), "10": layer("metallic")}, "meshes": []}
        mats = [o for o in sync.collect(snap) if o["op"] == "material"]
        return mats[0].get("nt") if mats else "nothing"

    def test_values_have_octanes_pin_names(self):
        for kind, name in (("metallic", "metallicModel"), ("diffuse", "diffuseModel")):
            for k in (kind, name):
                op = self.op(k, dict(self.MAT, specular_tex="/s.png"))
                if kind == "metallic":      # the colour's pin, nothing else may go there
                    self.assertEqual(op["colorPin"], "specular")
                    self.assertFalse({"specular", "specularTex"} & (set(op) | set(op["values"])), k)
                else:
                    self.assertIs(op["values"]["matte"], False)
                    self.assertNotIn("shadowCatcher", op["values"])

    def test_toon_shows_without_a_toon_light(self):
        self.assertEqual(self.op("toonModel")["values"]["toonLightMode"], 1)
        self.assertEqual(self.op("toon")["values"]["toonLightMode"], 0, "a layer keeps Octane's start")

    def test_sync_uses_the_model_the_surface_ends_up_with(self):
        s = Sync(None)
        shader = {"kind": "octane_bridge.glossyModel", "version": 1, "values": {}}
        self.assertEqual(self.sent(s, kit_layer=9, shader=shader), "NT_MAT_GLOSSY")
        self.assertIsNone(self.sent(s, kit_layer=9), "a plain Material covers it")
        self.assertEqual(self.sent(s, kit_layer=9, shader=shader), "NT_MAT_GLOSSY")
        self.assertIsNone(self.sent(s, kit_layer=9, shader=dict(shader, mixed=True)))
        self.assertEqual(self.sent(s, kit_layer=10, shader=shader), "NT_MAT_METAL", "a kit's layer above")
        other = dict(shader, kind="studio.velvet")
        self.assertIsNone(self.sent(s, shader=other))


class TransparentBackgroundTests(unittest.TestCase):
    """The Render item's checkbox is the Octane kernel's Alpha Channel."""

    def alpha(self, sync, on):
        """The pin's value in what a sync sends; None when nothing is sent."""
        out = sync.collect({"render": {"transparent_film": on}, "materials": {}, "meshes": []})
        found = [v for o in out if o["op"] == "nodepins" for k, v in o["pins"].items() if k == "alphachannel"]
        return found[-1] if found else None

    def test_on_and_off(self):
        s = Sync(None)
        self.assertFalse(self.alpha(s, False))
        self.assertIs(self.alpha(s, True), True)
        self.assertIsNone(self.alpha(s, True), "nothing new")
        self.assertIs(self.alpha(s, False), False)
        self.assertNotIn("alphaChannel", s.node_values.get("kernel") or {}, "the setting is left alone")

    def test_the_kernels_own_alpha_channel_stays_on(self):
        s = Sync(None)
        s.node_values = {"kernel": {"alphaChannel": True}}
        self.assertIs(self.alpha(s, False), True)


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
        self.assertEqual(inner["links"]["texture"]["nt"], "NT_TEX_RGB", "the loop stops at the colour")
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


class OctaneTextureTests(unittest.TestCase):
    """The nodes made from Octane's own list (node_kinds.py)."""

    def tree(self, kind, links=None, layers=None, **values):
        every = dict(layers or {}, **{"1": wired(kind, links or {}, **values)})
        return materials.node_tree("1", every)

    def test_the_noises_and_the_rest_are_in_the_menu(self):
        with open(os.path.join(ROOT, "kit.toml"), "rb") as f:
            paths = {m["path"]: m["command"] for m in tomllib.load(f)["menu"]}
        self.assertEqual(paths["Octane/Add Node/Noise/Noise Texture"],
                         "operandi.shader.create octane_bridge.noiseTexture")
        for path in ("Noise/Fractal Noise", "Noise/Turbulence Texture", "Noise/Cell Noise",
                     "Pattern/Checks Texture", "Geometry/Dirt Texture", "Colour/Gradient Map"):
            self.assertIn("Octane/Add Node/" + path, paths)

    def test_an_untouched_node_sends_no_values(self):
        for name, spec in materials.NODE_KINDS.items():
            if spec.get("group"):
                tree = self.tree(name)
                self.assertEqual((tree["values"], tree["links"]), ({}, {}), name)

    def test_every_value_goes_to_a_pin_octane_listed(self):
        with open(node_kinds.FILE) as f:
            pins = {n["nt"]: {p["name"] for p in n["pins"]} for n in json.load(f)["nodes"]}
        for name, spec in materials.NODE_KINDS.items():
            if not spec.get("group"):
                continue
            changed = {}
            for f in spec["fields"]:
                changed[f["key"]] = {"check": not f["default"], "text": "x", "color": [0.11, 0.22, 0.33],
                                     "choice": 1 if f["default"] == 0 else 0}.get(f["kind"])
                if changed[f["key"]] is None:
                    changed[f["key"]] = f["default"] + 1
            tree = self.tree(name, **changed)
            sent = (set(tree["values"]) | set(tree["links"])) - {"filename"}
            want = pins[spec["nt"]] - {"colorSpace"}
            self.assertEqual(sent, want, name)

    def test_noise_values_transform_and_projection(self):
        tree = self.tree("noiseTexture", octaves=8, omega=0.5, projection=2, transform_positionX=3.0,
                         transform_scaleX=2.0, transform_scaleY=2.0, transform_scaleZ=2.0)
        self.assertEqual(tree["nt"], "NT_TEX_NOISE")
        self.assertEqual(tree["values"], {"octaves": 8, "transform": [
            [2.0, 0.0, 0.0, 3.0], [0.0, 2.0, 0.0, 0.0], [0.0, 0.0, 2.0, 0.0]]})
        self.assertEqual(tree["links"]["projection"]["nt"], "NT_PROJ_BOX")

    def test_a_transform_reads_like_an_items(self):
        def rows(kind):
            fields = materials.NODE_KINDS[kind]["fields"]
            at = next(i for i, f in enumerate(fields) if f["role"] == "transform")
            self.assertEqual({f["role"] for f in fields[at:]}, {"transform"}, "together, last")
            return [(f["label"], f["kind"]) for f in fields[at:]]
        self.assertEqual(rows("noiseTexture"), (
            [("Position " + a, "distance") for a in "XYZ"] + [("Rotation " + a, "angle") for a in "XYZ"]
            + [("Scale Factor " + a, "number") for a in "XYZ"]))
        # in UV space: no metres, one angle
        self.assertEqual(rows("imageTexture"), [
            ("Position X", "number"), ("Position Y", "number"), ("Rotation Z", "angle"),
            ("Scale Factor X", "number"), ("Scale Factor Y", "number")])

    def test_options_have_octanes_names_and_send_its_values(self):
        def options(kind, key):
            f = next(f for f in materials.NODE_KINDS[kind]["fields"] if f["key"] == key)
            return [name for name, _ in f["choices"]]
        self.assertEqual(options("noiseTexture", "noiseType"),
                         ["Perlin", "Turbulence", "Circular", "Chips", "Voronoi"])
        self.assertEqual(options("mathBinaryTexture", "operationType")[:2], ["Add", "Divide"])
        # Octane's numbers aren't the places in its list
        tree = self.tree("mathBinaryTexture", operationType=1)
        self.assertEqual(tree["values"]["operationType"], 3)
        for name, spec in materials.NODE_KINDS.items():
            for f in spec["fields"]:
                if f["kind"] == "choice":
                    names = [c[0] for c in f["choices"]]
                    self.assertEqual(len(names), len(set(names)), (name, f["key"]))

    def test_every_row_of_a_node_has_a_label_of_its_own(self):
        # Operandi keeps a row's typed text and focus by its label
        for name, spec in materials.NODE_KINDS.items():
            labels = [f["label"] for f in spec["fields"]]
            self.assertEqual(sorted(labels), sorted(set(labels)), name)

    def test_rotation_about_z_turns_x_to_y(self):
        m = node_kinds.matrix({"rotationZ": math.pi / 2})
        self.assertEqual([row[0] for row in m], [0.0, 1.0, 0.0])
        self.assertIsNone(node_kinds.matrix({"scaleX": 1.0}))

    def test_a_pin_name_with_a_space_and_a_vector_pin(self):
        tree = self.tree("falloffTexture", falloff_index=2.0, direction_x=1.0, mode=1)
        self.assertEqual(tree["values"], {"falloff index": 2.0, "direction": [1.0, 1.0, 0.0], "mode": 1})

    def test_a_colour_on_an_empty_texture_pin_is_a_node_and_a_wire_replaces_it(self):
        # Octane ignores a plain value on a texture pin without a default node
        tree = self.tree("addTexture", texture1=[0.5, 0.0, 0.0])
        self.assertEqual(tree["links"]["texture1"]["values"], {"value": [0.5, 0.0, 0.0]})
        self.assertNotIn("texture1", tree["values"])
        tree = self.tree("addTexture", {"texture1": "2"}, {"2": layer("turbulenceTexture", octaves=3)},
                         texture1=[0.5, 0.0, 0.0])
        self.assertEqual(tree["links"]["texture1"]["nt"], "NT_TEX_TURBULENCE")

    def test_the_mix_texture_colours_reach_octane(self):
        tree = self.tree("mixTexture", texture1=[1.0, 0.0, 0.0])
        self.assertEqual(tree["links"]["texture1"]["values"]["value"], [1.0, 0.0, 0.0])
        self.assertEqual(tree["values"], {"amount": 0.5})

    def test_a_noise_drives_the_roughness(self):
        layers = {"10": wired("universal", {"roughness": "11"}), "11": layer("noiseTexture", contrast=1.0)}
        op = materials.material_op("A", {}, layers["10"], NoFiles(), layers)
        self.assertEqual(op["tree"]["links"]["roughness"]["values"], {"contrast": 1.0})

    def test_old_image_layers_keep_their_gamma_and_file(self):
        tree = self.tree("imageTexture", filename="/a.png", gamma=2.2)
        self.assertEqual((tree["values"], tree["links"]), ({"filename": "/a.png", "gamma": 2.2}, {}))


if __name__ == "__main__":
    unittest.main()
