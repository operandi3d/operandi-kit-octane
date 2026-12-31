# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
import os
import re
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

import octane_bridge as kit  # noqa: E402
from octane_bridge import comp_looks, comp_menu, comp_stack, compositor  # noqa: E402
from test_comp_stack import TIME, comps  # noqa: E402

PASSES = [{"id": 0, "name": "Beauty"}, {"id": 4, "name": "Diffuse"}]


def sent(c):
    return {e["id"]: e for e in compositor.comps_op(c, PASSES)[0]["comps"][0]["layers"]}


def add(c, kind):
    return c["layers"][compositor.new_layer(c, kind)]


class ColourTest(unittest.TestCase):
    def test_a_curve_goes_as_points_and_not_as_pins(self):
        c = comps()
        l = add(c[0], "curve")
        e = sent(c)[l["id"]]
        self.assertEqual(e["curve"], {"primary": [], "red": [], "green": [], "blue": []})
        comp_stack.set_value(c, l["id"], "pin_curve_shadows", "0.2")
        comp_stack.set_value(c, l["id"], "pin_curve_blue_highlights", "0.8")
        comp_stack.set_value(c, l["id"], "pin_customCurveMode", "Each RGB channel")
        e = sent(c)[l["id"]]
        self.assertEqual(e["pins"], {"customCurveMode": 0})
        self.assertEqual(e["curve"]["primary"], [[0.0, 0.0], [0.25, 0.2], [1.0, 1.0]])
        self.assertEqual(e["curve"]["blue"], [[0.0, 0.0], [0.75, 0.8], [1.0, 1.0]])
        self.assertEqual(e["curve"]["red"], [])
        comp_stack.set_value(c, l["id"], "pin_customCurveMaxValue", "10")
        self.assertEqual(sent(c)[l["id"]]["curve"]["primary"][1], [2.5, 2.0])
        fields = [f["key"] for f in comp_menu.property_fields(l)]
        self.assertIn("pin_curve_midtones", fields)                 # a stopwatch each

    def test_a_keyed_point_of_a_curve_always_counts(self):
        c = comps()
        l = add(c[0], "curve")
        comp_stack.set_value(c, l["id"], "pin_curve_shadows", "0.2")
        l["keys"] = ["pin_curve_midtones"]
        self.assertEqual(sent(c)[l["id"]]["curve"]["primary"], [[0.0, 0.0], [0.25, 0.2], [0.5, 0.5], [1.0, 1.0]])

    def test_the_service_only_takes_whole_names_of_looks(self):
        try:
            from lupa import lua54
        except ImportError:
            self.skipTest("lupa not installed")
        path = os.path.join(os.path.dirname(__file__), "..", "..", "octane", "OperandiLiveBridge_service.lua")
        with open(path, encoding="utf-8") as f:
            code = re.search(r"function COMP.ocioNamed.*?\nend\n", f.read(), re.S).group(0)
        named = lua54.LuaRuntime().execute("local COMP = {}\n" + code + "\nreturn COMP.ocioNamed")
        config = ("colorspaces:\n  - !<ColorSpace>\n    name: linear\nlooks:\n  - !<Look>\n    name: warm film\n"
                  "  - !<Look> {name: soft, process_space: linear}\n")
        self.assertTrue(named(config, "warm film"))
        self.assertTrue(named(config, "soft"))
        for wrong in ("warm", "Warm film", "linear", "nothing"):
            self.assertFalse(named(config, wrong), wrong)

    def test_a_lut_needs_a_file(self):
        c = comps()
        l = add(c[0], "lut")
        self.assertFalse(sent(c)[l["id"]]["on"])
        with self.assertRaises(ValueError):
            comp_stack.set_value(c, l["id"], "file", "/no/such.cube")
        with tempfile.NamedTemporaryFile(suffix=".cube") as f:
            comp_stack.set_value(c, l["id"], "file", f.name)
            e = sent(c)[l["id"]]
            self.assertEqual((e["file"], e["on"]), (f.name, True))
        # as an effect too
        fx = compositor.add_effect(c[0]["layers"][0], "lut")
        self.assertEqual(comp_menu.effect_menu(fx)[4]["field"]["key"], "file")

    def test_an_ocio_look_is_chosen_by_name(self):
        c = comps()
        l = add(c[0], "ociolook")
        with mock.patch.object(comp_menu, "LOOKS", ["Warm", "Cold"]):
            field = comp_menu.look_fields(l)[0]["field"]
            self.assertEqual((field["choices"], field["value"]), (["None", "Warm", "Cold"], "None"))
            comp_stack.set_value(c, l["id"], "ocio", "Warm")
            self.assertEqual((sent(c)[l["id"]]["ocioLook"], sent(c)[l["id"]]["on"]), ("Warm", True))
            comp_stack.set_value(c, l["id"], "ocio", "None")
        self.assertFalse(sent(c)[l["id"]]["on"])


class LookTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        p = mock.patch.object(comp_looks, "FOLDER", self.dir.name)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(comp_looks.CLIP.clear)

    def test_a_look_goes_onto_another_comp_and_makes_way_for_the_next(self):
        c = comps()
        l = add(c[0], "contrast")
        l.update(amount=2.0, keys=["amount"], start=5)
        self.assertEqual(comp_looks.save(c[0]), c[0]["name"])
        self.assertEqual(comp_looks.save(c[0]), c[0]["name"] + " 2")
        self.assertEqual(comp_looks.names(), [c[0]["name"], c[0]["name"] + " 2"])
        other = comps()[0]
        before = [x["id"] for x in other["layers"]]
        new, gone = comp_looks.apply(other, c[0]["name"])
        self.assertEqual(gone, [])
        self.assertTrue(all(x["kind"] not in compositor.SOURCES for x in new))
        mine = new[-1]
        self.assertEqual((mine["amount"], mine["look"]), (2.0, c[0]["name"]))
        self.assertFalse({"keys", "start"} & set(mine))
        ids = [x["id"] for x in other["layers"]]
        self.assertEqual(ids[:len(before)], before)
        self.assertEqual(len(set(ids)), len(ids))
        again, gone = comp_looks.apply(other, c[0]["name"] + " 2")
        self.assertEqual([g["id"] for g in gone], [x["id"] for x in new])
        self.assertEqual(len(other["layers"]), len(before) + len(again))

    def test_a_look_as_a_new_comp_keeps_layers_effects_and_mattes(self):
        c = comps()
        comp_looks.save(c[0])
        at = comp_looks.as_comp(c, c[0]["name"])
        a, b = c[0]["layers"], c[at]["layers"]
        self.assertEqual([l["kind"] for l in b], [l["kind"] for l in a if l["kind"] != "comp"])
        for l in b:
            self.assertTrue(l["id"].startswith(c[at]["id"] + "l"))
            for t in comp_looks._targets(l)[1:]:
                self.assertTrue(t["id"].startswith(l["id"]))
            if l.get("matte"):
                self.assertIn(l["matte"]["layer"], [x["id"] for x in b])
        self.assertTrue(any(l.get("matte") for l in b))

    def test_other_files_are_turned_down_and_names_stay_in_the_folder(self):
        for i, text in enumerate(("no json", "[]", '{"layers": [{"kind": "nuke", "id": "a"}]}',
                                  '{"layers": [{"kind": "contrast"}]}')):
            with open(os.path.join(self.dir.name, "bad%d.json" % i), "w") as f:
                f.write(text)
            with self.assertRaises(ValueError):
                comp_looks.load("bad%d" % i)
        self.assertEqual(os.path.dirname(comp_looks.path_of("../../x")), self.dir.name)
        with self.assertRaises(ValueError):
            comp_looks.path_of(" .. ")

    def test_a_deleted_look_lies_in_deleted(self):
        c = comps()
        n = comp_looks.save(c[0])
        comp_looks.delete(n)
        self.assertEqual(comp_looks.names(), [])
        self.assertEqual(os.listdir(os.path.join(self.dir.name, "Deleted")), [n + ".json"])

    def test_before_leaves_effects_and_adjustments_out(self):
        c = comps()
        look, screen = add(c[0], "contrast"), add(c[0], "agx")
        e = sent(comp_looks.before(c))
        self.assertFalse(e[look["id"]]["on"])
        self.assertTrue(e[screen["id"]]["on"])
        self.assertNotIn("c1l2e1", [k["id"] for k in e["c1l2"].get("children") or ()])
        self.assertIn("c1l2e1", [k["id"] for k in sent(c)["c1l2"]["children"]])   # the comps stay


class ActionTest(unittest.TestCase):
    """What the view's menus send, through the kit's command."""

    def setUp(self):
        LookTest.setUp(self)
        p = mock.patch.dict(sys.modules, operandi=types.ModuleType("operandi"))
        p.start()
        self.addCleanup(p.stop)
        view, index = dict(kit._comp_view), kit._comp_index
        self.addCleanup(lambda: (kit._comp_view.update(view), setattr(kit, "_comp_index", index)))
        kit._comp_view.update(selected="c1l2", closed=set(), opened=set(), hidden=set(), before=False)
        kit._comp_index = 0
        for name, stand_in in (("_comp_holder_id", lambda create=False: 7), ("_comp_query", lambda frames=None: {})):
            p = mock.patch.object(kit, name, stand_in)
            p.start()
            self.addCleanup(p.stop)
        self.c = comps()

    def do(self, action, id="", **more):
        a = dict.fromkeys(("key", "value", "to", "place", "start", "end"))
        a.update({k: more.pop(k) for k in list(more) if k in a})
        return kit._comp_stack_action(self.c, action, id, rest=more, **a)

    def test_effects_are_copied_to_another_layer(self):
        self.assertFalse(self.do("copyfx", "c1l2"))
        self.assertTrue(self.do("pastefx", "c1l1"))
        self.assertTrue(self.do("pastefx", "c1l1"))
        fx = self.c[0]["layers"][0]["effects"]
        self.assertEqual([e["id"] for e in fx], ["c1l1e%d" % (i + 1) for i in range(len(fx))])
        self.assertEqual(dict(fx[0], id=""), dict(self.c[0]["layers"][1]["effects"][0], id=""))
        with self.assertRaises(ValueError):
            self.do("pastefx", "c1l4")                                # an adjustment

    def test_looks_from_the_menu(self):
        self.assertFalse(self.do("keeplook", "c1"))
        name = comp_looks.names()[0]
        self.assertTrue(self.do("uselook", value=name))
        self.assertTrue(self.do("looktocomp", value=name))
        self.assertEqual((len(self.c), kit._comp_index), (len(comps()) + 1, len(comps())))
        self.assertFalse(self.do("deletelook", value=name))

    def test_before_is_a_switch_for_the_live_picture(self):
        went = []
        with mock.patch.object(kit, "_send_comps", lambda *a, **k: went.append(kit._comp_view["before"])), \
                mock.patch.object(kit, "_need_live", lambda: None):
            self.assertFalse(self.do("before"))
            self.assertFalse(self.do("before"))
        self.assertEqual(went, [True, False])


if __name__ == "__main__":
    unittest.main()
