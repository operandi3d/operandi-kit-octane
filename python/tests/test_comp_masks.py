# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
import json
import os
import sys
import tempfile
import unittest
import zlib

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from octane_bridge import comp_masks, compositor  # noqa: E402

PASSES = [{"id": 0, "name": "Beauty"}, {"id": 3, "name": "Diffuse"}]
P = "NT_OUTPUT_AOV_LAYER_"


def comp():
    comps = []
    compositor.new_comp(comps, "Grade")
    c = comps[0]
    compositor.new_layer(c, "pass", "Beauty")
    compositor.new_layer(c, "pass", "Diffuse", "Add", 0.5)
    return comps


class KindsTest(unittest.TestCase):
    def test_every_kind_is_an_octane_layer_with_a_category(self):
        self.assertEqual(compositor.KIND_NAMES[:6],
                         ["pass", "imager", "brightness", "contrast", "saturation", "hue"])
        self.assertEqual(len(set(compositor.KIND_NAMES)), len(compositor.KINDS))
        for k in compositor.KINDS:
            self.assertIn(k[4], compositor.CATEGORIES)
            self.assertEqual(k[2], k[2].upper())

    def test_effects_and_pins_go_inside_their_layer(self):
        comps = comp()
        top = comps[0]["layers"][1]
        compositor.add_effect(top, "bloom")
        compositor.add_effect(top, "blur", 3)
        compositor.set_pin(top["effects"][0], "intensity", "0.4")
        compositor.set_pin(top, "preMultiply", "false")
        with self.assertRaises(ValueError):
            compositor.add_effect(top, "pass")
        compositor.new_layer(comps[0], "contrast")
        with self.assertRaises(ValueError):
            compositor.add_effect(comps[0]["layers"][2], "bloom")
        op, _ = compositor.comps_op(comps, PASSES)
        e = op["comps"][0]["layers"][1]
        self.assertEqual(e["pins"], {"preMultiply": False, "input": 3})
        self.assertEqual([x["nt"] for x in e["children"]], [P + "ADD_BLOOM", P + "BLUR"])
        self.assertEqual(e["children"][0]["pins"], {"intensity": 0.4})
        self.assertEqual(e["children"][1]["pins"], {"radius": 3.0})

    def test_octanes_own_blend_modes_and_pins_once_listed(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "comp_layers.json")
            with open(path, "w") as f:
                json.dump({"blends": [{"name": "BLEND_MODE_NORMAL", "value": 16},
                                      {"name": "BLEND_MODE_LINEAR_LIGHT", "value": 30}],
                           "nodes": [{"nt": P + "ADD_BLOOM", "pins": ["enabled", "intensity"]}]}, f)
            self.assertTrue(compositor.load_types(path))
        try:
            self.assertEqual(compositor.blend_name("linear light"), "Linear Light")
            self.assertEqual(compositor.BLEND_VALUES["Add"], 0)
            op, _ = compositor.comps_op(comp(), PASSES)
            self.assertEqual([e["blend"] for e in op["comps"][0]["layers"]], [16, 0])
            layer = compositor.add_effect(comp()[0]["layers"][0], "bloom")
            compositor.set_pin(layer, "intensity", 2)
            with self.assertRaises(ValueError):
                compositor.set_pin(layer, "nope", 1)
        finally:
            compositor.OCTANE.update(blends=[], pins={})


class MasksTest(unittest.TestCase):
    def test_cryptomatte_mask_picks_like_after_effects(self):
        layer = comp()[0]["layers"][1]
        m = comp_masks.new_mask(layer, "crypto", type="object")
        comp_masks.pick(m, "Wheel")
        comp_masks.pick(m, "Body", "add")
        comp_masks.pick(m, "Wheel", "remove")
        self.assertEqual(m["mattes"], ["Body"])
        comp_masks.pick(m, "Glass")
        self.assertEqual(m["mattes"], ["Glass"])
        e = comp_masks.mask_element(layer, "/nowhere", (100, 50))
        self.assertEqual(e["nt"], P + "MASK_WITH_LAYERS")
        src = e["children"][0]
        self.assertEqual(src["nt"], P + "BLEND_CRYPTOMATTE_MASK")
        self.assertEqual(src["pins"], {"cryptomatteType": 2008, "cryptomatteMattes": "Glass"})

    def test_a_first_subtracting_mask_keeps_everything_else(self):
        layer = comp()[0]["layers"][1]
        comp_masks.new_mask(layer, "crypto", mode="subtract", mattes="Car", feather=2)
        src = comp_masks.mask_element(layer, "/nowhere", (100, 50))["children"][0]
        self.assertEqual([x["nt"] for x in src["children"]], [P + "BLUR", P + "INVERT"])

    def test_a_cryptomatte_layer_always_names_its_pass_for_octane(self):
        comps = comp()
        compositor.new_layer(comps[0], "cryptomatte")
        op, _ = compositor.comps_op(comps, PASSES, "/nowhere", (64, 32))
        crypto = [e for e in op["comps"][0]["layers"] if e["nt"] == P + "BLEND_CRYPTOMATTE_MASK"]
        self.assertEqual(crypto[0]["pins"]["cryptomatteType"], 2001)

    def test_feather_and_expand_in_pixels_become_parts_of_the_width(self):
        layer = comp()[0]["layers"][1]
        comp_masks.new_mask(layer, "crypto", mattes="Car", feather=10, expand=-1000)
        src = comp_masks.mask_element(layer, "/nowhere", (1000, 500))["children"][0]
        blur, = [x for x in src["children"] if x["nt"] == P + "BLUR"]
        grow, = [x for x in src["children"] if x["nt"] == P + "EXPAND_CONTRACT"]
        self.assertAlmostEqual(blur["pins"]["radius"], 0.01)
        self.assertAlmostEqual(grow["pins"]["distance"], -comp_masks.EXPAND_MAX)

    def test_drawn_shapes_become_png_masks(self):
        comps = comp()
        layer = comps[0]["layers"][1]
        comp_masks.new_mask(layer, "ellipse", box="0.2 0.2 0.8 0.8")
        comp_masks.new_mask(layer, "rect", mode="intersect", box=[0.0, 0.5, 1.0, 1.0])
        with tempfile.TemporaryDirectory() as d:
            op, _ = compositor.comps_op(comps, PASSES, d, (64, 32))
            mask = op["comps"][0]["layers"][1]["children"][0]
            ell, rect = mask["children"]
            self.assertEqual((ell["blend"], rect["blend"]), (16, 14))
            for e in (ell, rect):
                self.assertEqual(e["nt"], P + "BLEND_TEXTURE")
                self.assertTrue(os.path.isfile(e["texFile"]))
            w, h, pixels = read_png(rect["texFile"])
            self.assertEqual((w, h), (64, 32))
            self.assertEqual((pixels[0][0], pixels[31][0]), (0, 255))     # bottom half white
            w, h, pixels = read_png(ell["texFile"])
            self.assertEqual((pixels[16][32], pixels[0][0]), (255, 0))
            self.assertTrue(any(0 < v < 255 for v in pixels[16]))       # soft edge
            # the same shape again: the same file
            again, _ = compositor.comps_op(comps, PASSES, d, (64, 32))
            self.assertEqual(again["comps"][0]["layers"][1]["children"][0]["children"][1]["texFile"],
                             rect["texFile"])

    def test_bad_values_are_refused(self):
        layer = comp()[0]["layers"][0]
        with self.assertRaises(ValueError):
            comp_masks.new_mask(layer, "star")
        m = comp_masks.new_mask(layer, "rect")
        with self.assertRaises(ValueError):
            comp_masks.update_mask(m, box="1 2 3")
        with self.assertRaises(ValueError):
            comp_masks.update_mask(m, mode="xor")


class TrackMatteTest(unittest.TestCase):
    def test_the_matte_layer_is_hidden_and_copied_into_its_user(self):
        comps = comp()
        layers = comps[0]["layers"]
        compositor.new_layer(comps[0], "cryptomatte")
        compositor.set_pin(layers[2], "cryptomatteMattes", "Car")
        comp_masks.set_matte(layers, 1, 2, "luma inverted")
        op, _ = compositor.comps_op(comps, PASSES)
        elems = op["comps"][0]["layers"]
        self.assertFalse(elems[2]["on"])
        tm = elems[1]["children"][0]
        self.assertEqual((tm["nt"], tm["pins"]["maskChannel"]), (P + "MASK_WITH_LAYERS", 12))
        copy = tm["children"][0]
        self.assertEqual((copy["id"], copy["on"], copy["blend"]), (layers[2]["id"] + "@" + layers[1]["id"], True, 16))
        self.assertIn("track matte of", "\n".join(compositor.describe(comps, 0)))
        comp_masks.set_matte(layers, 1, None)
        op, _ = compositor.comps_op(comps, PASSES)
        self.assertTrue(op["comps"][0]["layers"][2]["on"])
        with self.assertRaises(ValueError):
            comp_masks.set_matte(layers, 1, 1)


def read_png(path):
    with open(path, "rb") as f:
        return _chunks(f.read())


def _chunks(data):
    import struct
    pos, idat, w, h = 8, b"", 0, 0
    while pos < len(data):
        n, kind = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + n]
        if kind == b"IHDR":
            w, h = struct.unpack(">II", body[:8])
        elif kind == b"IDAT":
            idat += body
        pos += 12 + n
    raw = zlib.decompress(idat)
    rows = [raw[y * (w + 1) + 1:(y + 1) * (w + 1)] for y in range(h)]
    return w, h, rows


class AdjustmentMaskTest(unittest.TestCase):
    """Leo, 2026-12-11: can't adjustment layers have masks? As in AE (and
    qkLiveBridge), they work only inside their masks and track matte."""

    def test_a_masked_adjustment_becomes_a_group_over_a_copy_of_the_stack(self):
        comps = []
        compositor.new_comp(comps)
        compositor.new_layer(comps[0], "pass", "Beauty")
        compositor.new_layer(comps[0], "blur")
        compositor.new_layer(comps[0], "solid")
        blur, solid = comps[0]["layers"][1], comps[0]["layers"][2]
        comp_masks.set_matte(comps[0]["layers"], 1, 2, "alpha")
        op, _ = compositor.comps_op(comps, PASSES)
        layers = op["comps"][0]["layers"]
        self.assertEqual([e["id"] for e in layers], [comps[0]["layers"][0]["id"], blur["id"] + "#adj",
                                                     solid["id"]])
        group = layers[1]
        self.assertTrue(group["nt"].endswith("BLEND_LAYERS"))
        kids = [e["id"] for e in group["children"]]
        self.assertEqual(kids, [comps[0]["layers"][0]["id"] + "@" + blur["id"], blur["id"],
                                blur["id"] + "#tm"])
        self.assertFalse(layers[2]["on"])                   # the matte layer is hidden
        self.assertNotIn("_adjmask", json.dumps(op))


if __name__ == "__main__":
    unittest.main()
