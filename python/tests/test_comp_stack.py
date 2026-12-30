# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from octane_bridge import comp_masks, comp_stack, compositor  # noqa: E402

TIME = {"start": 0, "end": 120, "now": 10}


def comps():
    out = []
    compositor.new_comp(out, "Grade")
    compositor.new_comp(out, "Light Mix")
    c = out[0]
    compositor.new_layer(c, "pass", "Beauty")
    compositor.new_layer(c, "pass", "Diffuse", "Add", 0.5)
    compositor.new_layer(c, "cryptomatte")
    compositor.new_layer(c, "contrast", amount=0.2)
    layers = c["layers"]
    compositor.add_effect(layers[1], "bloom")
    comp_masks.new_mask(layers[1], "rect")
    comp_masks.set_matte(layers, 1, 2, "luma")
    layers[1]["start"] = 12
    return out


class StackTest(unittest.TestCase):
    def test_comps_are_tabs_and_layers_rows_top_first(self):
        s = comp_stack.build(comps(), 0, "c1l2", set(), TIME, {"c1l2": [12, 48]})
        self.assertEqual([t["label"] for t in s["tabs"]], ["Grade", "Light Mix"])
        self.assertEqual(s["tab"], "c1")
        s["rows"] = [r for r in s["rows"] if "|" not in r["id"]]       # property rows: below
        self.assertEqual([r["id"] for r in s["rows"]], ["c1l4", "c1l3", "c1l2", "c1l2e1", "c1l2m1", "c1l1"])
        diffuse = s["rows"][2]
        self.assertTrue(diffuse["selected"] and diffuse["open"])
        self.assertEqual(diffuse["cells"]["opacity"], 50.0)
        self.assertEqual(diffuse["cells"]["mode"]["value"], "Add")
        self.assertEqual(diffuse["cells"]["matte"]["value"], "Cryptomatte Matte, Normal 100%")
        self.assertEqual((diffuse["bar"], diffuse["keys"]), ([12, 120], [12, 48]))
        matte = s["rows"][1]
        self.assertTrue(matte["dim"])
        self.assertIn("matte of", matte["note"])
        contrast = s["rows"][0]
        self.assertNotIn("mode", contrast["cells"])          # an adjustment doesn't blend
        closed = comp_stack.build(comps(), 0, None, {"c1l2"}, TIME)
        self.assertFalse([r for r in closed["rows"] if r["id"] == "c1l2"][0]["open"])

    def test_cells_moves_and_solo(self):
        c = comps()
        comp_stack.set_value(c, "c1l2", "opacity", "25")
        comp_stack.set_value(c, "c1l2", "mode", "Screen")
        comp_stack.set_value(c, "c1l2", "matte", "None")
        comp_stack.set_value(c, "c1l2m1", "mode", "Subtract")
        comp_stack.set_value(c, "c1l2e1", "on", "false")
        layer = c[0]["layers"][1]
        self.assertEqual((layer["opacity"], layer["blend"], layer.get("matte")), (0.25, "Screen", None))
        self.assertEqual(layer["masks"][0]["mode"], "subtract")
        self.assertFalse(layer["effects"][0]["on"])
        with self.assertRaises(ValueError):
            comp_stack.set_value(c, "c9", "on", "true")
        self.assertTrue(comp_stack.move(c, "c1l1", "c1l3", "above"))
        self.assertEqual([l["id"] for l in c[0]["layers"]], ["c1l2", "c1l3", "c1l1", "c1l4"])
        self.assertFalse(comp_stack.move(c, "c1l2e1", "c1l3", "above"))
        comp_stack.set_value(c, "c1l1", "solo", "true")
        soloed = comp_stack.solo_applied(c)[0]["layers"]
        self.assertEqual([l["on"] for l in soloed if l["kind"] in compositor.SOURCES], [False, False, True])
        self.assertTrue(c[0]["layers"][0]["on"])           # the comps themselves keep their switches

    def test_written_only_when_changed(self):
        with tempfile.TemporaryDirectory() as d:
            s = comp_stack.build(comps(), 0, None, set(), TIME)
            self.assertTrue(comp_stack.write(d, s))
            self.assertFalse(comp_stack.write(d, s))
            with open(os.path.join(d, "comp_stack.json")) as f:
                self.assertEqual(json.load(f)["command"], "octane_bridge.compStack")
        self.assertEqual(comp_stack.time_of({"fps": 25, "start": 0, "end": 4, "current": 1}),
                         {"start": 0, "end": 100, "now": 25})


class ToolBarTest(unittest.TestCase):
    def test_the_bar_under_the_layers_has_its_icons_and_row_tools(self):
        from octane_bridge import comp_stack as cs
        tools = cs.tools()
        self.assertEqual([t["action"] for t in tools],
                         ["newcomp", "showcomp", "grapheditor", "duplicate", "delete"])
        for t in tools:
            self.assertTrue(os.path.isfile(t["icon"]), t["icon"])
        self.assertEqual([t["action"] for t in tools if t["row"]], ["duplicate", "delete"])
        self.assertEqual(cs.build([], 0, None, set(), None)["tools"], tools)


class MenuBesideTest(unittest.TestCase):
    def test_a_mask_menu_leaves_out_what_its_row_shows(self):
        from octane_bridge import comp_menu
        layer = {"id": "c1l1", "kind": "pass", "pass": "Beauty", "layers": []}
        mask = comp_masks.new_mask(layer, "ellipse", box="0.2 0.2 0.8 0.8")
        menu = comp_stack._menu_beside(comp_menu.mask_menu(mask), mask,
                                       {"on": True, "name": "", "mode": "Add", "opacity": 100})
        keys = [e["field"]["key"] for e in menu if "field" in e]
        self.assertEqual(keys, ["invert"])
        self.assertIn("Delete Mask", [e.get("label") for e in menu])
        self.assertFalse(menu[0].get("separator"))



class AnimatedBoxTest(unittest.TestCase):
    def test_a_drawn_masks_sides_are_values_with_stopwatches_and_follow_keys(self):
        from octane_bridge import comp_menu, comp_time
        layer = {"id": "c1l1", "kind": "pass", "pass": "Beauty"}
        comps_ = [{"id": "c1", "name": "Comp 1", "layers": [layer]}]
        mask = comp_masks.new_mask(layer, "rect", box="0.1 0.2 0.5 0.6")
        keys = [f["key"] for f in comp_menu.property_fields(mask)]
        for k in comp_time.BOX_KEYS:
            self.assertIn(k, keys)
        comp_stack.set_value(comps_, mask["id"], "boxRight", 80)
        self.assertAlmostEqual(mask["box"][2], 0.8)
        mask["keys"] = ["boxLeft"]
        later = comp_time.at_time(comps_, 10, {comp_time.channel(mask["id"], "boxLeft"): 0.3})
        self.assertAlmostEqual(later[0]["layers"][0]["masks"][0]["box"][0], 0.3)
        self.assertAlmostEqual(comp_time.get(mask, "boxTop"), 0.2)



if __name__ == "__main__":
    unittest.main()
