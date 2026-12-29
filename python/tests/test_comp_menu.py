# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from octane_bridge import comp_masks, comp_menu, comp_schema, comp_stack, comp_time, compositor, pages  # noqa: E402
from tests.test_comp_stack import TIME, comps  # noqa: E402


def fields(entries):
    """{key: field} of a menu, submenus too."""
    out = {}
    for e in entries:
        if "field" in e:
            out[e["field"]["key"]] = e["field"]
        out.update(fields(e.get("items") or ()))
    return out


def labels(entries):
    return [e.get("label") for e in entries if not e.get("separator")]


class MenuTest(unittest.TestCase):
    def test_a_layer_menu_has_its_settings_with_stopwatches_and_commands(self):
        c = comps()
        layer = c[0]["layers"][1]
        layer["keys"] = ["opacity"]
        menu = comp_menu.layer_menu(layer, ["Beauty", "Diffuse"])
        f = fields(menu)
        self.assertEqual(f["opacity"]["value"], 50.0)
        self.assertTrue(f["opacity"]["animated"])
        self.assertFalse(f["on"]["animated"])
        self.assertNotIn("animated", f["mode"])           # a mode isn't keyed
        self.assertIn("Screen", f["mode"]["choices"])
        for want in ("Change Pass", "Add Effect", "Add Mask", "Duplicate", "Delete"):
            self.assertIn(want, labels(menu))
        change = next(e for e in menu if e.get("label") == "Change Pass")
        diffuse = [i for g in change["items"] for i in (g.get("items") or [g]) if i["label"] == "Diffuse"]
        self.assertTrue(diffuse[0]["checked"])

    def test_pins_come_from_the_schema_and_set_as_octane_takes_them(self):
        c = comps()
        layer = c[0]["layers"][1]
        glare = compositor.add_effect(layer, "glare")
        f = fields(comp_menu.effect_menu(glare))
        self.assertEqual(f["pin_glare_power"]["value"], 0.1)
        self.assertEqual(f["pin_glare_ray_amount"]["decimals"], 0)
        self.assertIn("pin_spreadEnd", f)                  # in its Spread submenu
        comp_stack.set_value(c, glare["id"], "pin_glare_ray_amount", "4.4")
        self.assertEqual(glare["pins"]["glare_ray_amount"], 4)
        clamp = compositor.add_effect(layer, "clamp")
        comp_stack.set_value(c, clamp["id"], "pin_colorChannelGroup", "Alpha")
        self.assertEqual(clamp["pins"]["colorChannelGroup"], 2)
        self.assertEqual(fields(comp_menu.effect_menu(clamp))["pin_colorChannelGroup"]["value"], "Alpha")
        bright = c[0]["layers"][0]
        compositor.update_layer(bright, kind="brightness", amount=1.0)
        f = fields(comp_menu.layer_menu(bright, []))
        self.assertEqual(f["amount"]["label"], "Luminance")
        comp_stack.set_value(c, bright["id"], "amount", "2.5")
        self.assertEqual(bright["amount"], 2.5)
        with self.assertRaises(ValueError):
            comp_stack.set_value(c, bright["id"], "pin_nothing", "1")

    def test_new_adjustments_start_at_octanes_default(self):
        c = comps()
        compositor.new_layer(c[0], "brightness")
        self.assertEqual(c[0]["layers"][-1]["amount"], 1.0)     # not black
        op, _ = compositor.comps_op(c[:1], [])
        self.assertEqual(op["comps"][0]["layers"][-1]["pins"]["luminance"], 1.0)

    def test_masks_and_the_stack_menu(self):
        c = comps()
        mask = c[0]["layers"][1]["masks"][0]
        f = fields(comp_menu.mask_menu(mask))
        self.assertTrue(f["feather"]["animated"] is False and "animated" not in f["invert"])
        comp_stack.set_value(c, mask["id"], "feather", "12")
        comp_stack.set_value(c, mask["id"], "invert", "true")
        self.assertEqual((mask["feather"], mask["invert"]), (12.0, True))
        menu = comp_menu.stack_menu(["Beauty"])
        self.assertEqual(labels(menu)[:2], ["Add Layer", "Add Adjustment Layer"])
        passes = menu[0]["items"][0]
        self.assertEqual(passes["label"], "Render Pass")
        light = next(g for g in passes["items"] if g["label"] == "Light")
        self.assertIn({"label": "Light ID 2", "action": "add", "value": "pass:Light ID 2", "checked": False},
                      light["items"])

    def test_the_stack_file_carries_the_menus(self):
        s = comp_stack.build(comps(), 0, None, set(), TIME, {"c1l2e1": [5]}, ["Beauty"])
        self.assertTrue(s["menu"])
        self.assertIn("itself", s["no_drop"]["Grade"])     # the shown comp can't go into itself
        self.assertNotIn("Light Mix", s["no_drop"])         # another one is a pre-comp
        add = next(e for e in s["menu"] if e.get("label") == "Add Layer")
        pre = next(e for e in add["items"] if e.get("label") == "Pre-comp")
        self.assertEqual([e["label"] for e in pre["items"]], ["Light Mix"])
        rows = {r["id"]: r for r in s["rows"]}
        self.assertTrue(rows["c1l2"]["menu"] and rows["c1l2e1"]["menu"] and rows["c1l2m1"]["menu"])
        self.assertEqual(rows["c1l2e1"]["keys"], [5])
        folded = comp_stack.build(comps(), 0, None, {"c1l2"}, TIME, {"c1l2e1": [5]})
        self.assertEqual({r["id"]: r for r in folded["rows"]}["c1l2"]["keys"], [5])


class PropertyRowTest(unittest.TestCase):
    def test_values_twirl_open_under_their_layer_with_their_own_keys(self):
        c = comps()
        layer = c[0]["layers"][1]
        layer["keys"] = ["opacity"]
        s = comp_stack.build(c, 0, None, set(), TIME, {}, [], {"c1l2_opacity": [0.0, 24.0]})
        rows = {r["id"]: r for r in s["rows"]}
        op = rows["c1l2|opacity"]
        self.assertEqual((op["depth"], op["keys"], op["pinned"]), (1, [0.0, 24.0], True))
        self.assertEqual(op["field"]["label"], "Opacity")
        self.assertNotIn("c1l2|mode", rows)                       # a mode isn't keyed
        self.assertIn("c1l2e1|pin_bloom_power", rows)             # the bloom's, under it
        self.assertEqual(rows["c1l2e1|pin_bloom_power"]["depth"], 2)
        self.assertFalse(rows["c1l2e1"]["open"])                  # effects start folded
        self.assertIn("c1l2m1|feather", rows)
        ids = [r["id"] for r in s["rows"]]
        self.assertLess(ids.index("c1l2|opacity"), ids.index("c1l2e1"))
        opened = comp_stack.build(c, 0, None, set(), TIME, opened={"c1l2e1"})
        self.assertTrue({r["id"]: r for r in opened["rows"]}["c1l2e1"]["open"])


    def test_u_shows_only_keyed_values_then_hides_them(self):
        import octane_bridge as ob
        c = comps()
        c[0]["layers"][1]["keys"] = ["opacity"]
        saved = dict(ob._comp_view)
        try:
            ob._comp_view.update(selected="c1l2", closed=set(), opened=set(), hidden=set())

            def pinned():
                s = comp_stack.build(c, 0, None, ob._comp_view["closed"], TIME,
                                     hidden=ob._comp_view["hidden"])
                rows = {r["id"]: r for r in s["rows"]}
                return rows["c1l2"].get("open"), rows["c1l2|opacity"]["pinned"]

            self.assertEqual(pinned(), (True, True))       # open: everything shows
            ob._comp_reveal(c)
            self.assertEqual(pinned(), (False, False))     # U: all of it folds away
            ob._comp_reveal(c)
            self.assertEqual(pinned(), (False, True))      # U again: only keyed values
            ob._comp_view["selected"] = None
            ob._comp_reveal(c)                             # nothing chosen: every layer
            self.assertTrue({"c1l1", "c1l2", "c1l3", "c1l4"} <= ob._comp_view["hidden"])
        finally:
            ob._comp_view.clear()
            ob._comp_view.update(saved)


class SchemaTest(unittest.TestCase):
    def test_aovs_by_any_name_and_the_switch_that_turns_them_on(self):
        self.assertEqual(comp_schema.aov("Light ID 2")[2], 24)
        self.assertEqual(comp_schema.aov("light pass 2")[2], 24)
        self.assertEqual(comp_schema.aov("Light ID 9")[2], 85)
        self.assertEqual(comp_schema.aov("Z-Depth")[2], 1003)
        self.assertIsNone(comp_schema.aov("Nothing"))
        f = pages.FIELDS["passes"]
        self.assertEqual(comp_schema.pass_switch("Light ID 2", f), "passLight2")
        self.assertEqual(comp_schema.pass_switch("Diffuse", f), "passDiffuse")
        self.assertEqual(comp_schema.pass_switch("Normal (geometric)", f), "passGeometricNormal")
        self.assertIsNone(comp_schema.pass_switch("Beauty", f))
        # every AOV the menu offers reads as a pass the comp can use
        self.assertEqual(compositor._pass_id([], "Light ID 2"), 24)
        self.assertEqual(len({a[2] for a in comp_schema.AOVS}), len(comp_schema.AOVS))

    def test_the_schema_knows_every_kind(self):
        for k in compositor.KINDS:
            self.assertIn(k[2], comp_schema.PINS, k[0])
            if k[3]:
                self.assertIsNotNone(comp_schema.pin(k[2], k[3]), k[0])


class StackEditTest(unittest.TestCase):
    def test_duplicate_delete_and_place(self):
        c = comps()
        c[0]["layers"][1]["keys"] = ["opacity"]
        twin = comp_stack.duplicate(c, "c1l2")
        self.assertEqual(twin["id"], "c1l5")
        self.assertEqual([e["id"] for e in twin["effects"]], ["c1l5e1"])
        self.assertNotIn("keys", twin)
        self.assertEqual(c[0]["layers"][2]["id"], "c1l5")
        comp_stack.delete(c, "c1l3")                       # the matte: its user lets go
        self.assertNotIn("matte", c[0]["layers"][1])
        comp_stack.delete(c, "c1l2e1")
        self.assertNotIn("effects", c[0]["layers"][1])
        compositor.new_layer(c[0], "pass", "Emission")
        comp_stack.place_layer(c, 0, len(c[0]["layers"]) - 1, "c1l1", "above")
        self.assertEqual(c[0]["layers"][1]["pass"], "Emission")

    def test_key_frames_from_the_query(self):
        c = comps()
        c[0]["layers"][1]["keys"] = ["opacity"]
        answer = {"channels": [{"channel": "7:c1l2_opacity", "keys": [{"frame": 0}, {"frame": 24}]},
                               {"channel": "8:c1l2_opacity", "keys": [{"frame": 3}]}]}
        self.assertEqual(comp_time.key_frames(answer, 7, c), {"c1l2": [0.0, 24.0]})


class TabMenuTest(unittest.TestCase):
    def test_a_comp_tab_renames_shows_and_deletes(self):
        import octane_bridge as ob
        c = comps()
        tabs = comp_stack.build(c, 0, None, set(), TIME)["tabs"]
        actions = [e.get("action") for e in tabs[1]["menu"]]
        self.assertIn("deletecomp", actions)
        self.assertEqual(tabs[1]["menu"][0]["field"]["key"], "name")
        saved = ob._comp_index
        try:
            self.assertTrue(ob._comp_stack_action(c, "set", "c2", "name", "Mix", None, None, None, None, {}))
            self.assertEqual(c[1]["name"], "Mix")
            ob._comp_stack_action(c, "deletecomp", "c2", None, None, None, None, None, None, {})
            self.assertEqual([x["id"] for x in c], ["c1"])
        finally:
            ob._comp_index = saved


class CryptomatteTest(unittest.TestCase):
    """Leo, 2026-12-10: Cryptomatte was hard to use (names typed by hand)."""

    def test_a_click_picks_the_material_or_the_geometry_as_ae_does(self):
        c = comps()
        mask = c[0]["layers"][1]["masks"][0]                 # a rect mask
        crypto = comp_masks.new_mask(c[0]["layers"][1], "crypto")
        self.assertFalse(comp_masks.is_crypto(mask))
        self.assertEqual(comp_masks.pick_crypto(crypto, "Wood", "Table (mesh)"), ["Wood"])
        self.assertEqual(comp_masks.pick_crypto(crypto, "Metal", "Leg (mesh)", "add"), ["Wood", "Metal"])
        self.assertEqual(comp_masks.pick_crypto(crypto, "Wood", "x", "remove"), ["Metal"])
        self.assertEqual(comp_masks.crypto_note(crypto), "◈ Metal")
        layer = c[0]["layers"][2]                            # the cryptomatte layer
        layer.setdefault("pins", {})["cryptomatteType"] = 2003
        self.assertEqual(comp_masks.pick_crypto(layer, "Wood", "Table (mesh)"), ["Table (mesh)"])
        self.assertEqual(layer["pins"]["cryptomatteType"], comp_masks.GEOMETRY)
        self.assertEqual(layer["pins"]["cryptomatteMattes"], "Table (mesh)")
        rows = {r["id"]: r for r in comp_stack.build(c, 0, None, set(), TIME)["rows"]}
        self.assertIn("◈ Table (mesh)", rows["c1l3"]["note"])
        self.assertIn("clearmattes", [e.get("action") for e in comp_menu.layer_menu(layer, ())])

    def test_the_pipette_finds_the_only_cryptomatte_row(self):
        import types
        import octane_bridge as ob
        fake = types.ModuleType("operandi")
        fake.CommandError = type("CommandError", (Exception,), {})
        old_module = sys.modules.get("operandi")
        sys.modules["operandi"] = fake
        c = comps()
        saved = (ob._comps, ob._comps_kept[0], ob._load_comps, dict(ob._comp_view), ob._comp_index)
        try:
            ob._load_comps = lambda: c
            ob._comp_index = 0
            ob._comp_view["selected"] = None
            self.assertEqual(ob._comp_pick_target()["id"], "c1l3")   # the one there is
            comp_masks.new_mask(c[0]["layers"][0], "crypto")
            c[0]["layers"][2]["solo"] = True
            self.assertEqual(ob._comp_pick_target()["id"], "c1l3")   # two: the solo one
        finally:
            ob._comps, ob._comps_kept[0], ob._load_comps, _, ob._comp_index = saved
            ob._comp_view.clear()
            ob._comp_view.update(saved[3])
            if old_module is None:
                sys.modules.pop("operandi", None)
            else:
                sys.modules["operandi"] = old_module

    def test_a_pick_names_the_material_or_the_geometry_as_octane_does(self):
        import types
        import octane_bridge as ob
        c = comps()
        layer = c[0]["layers"][2]                            # the cryptomatte layer
        sync = types.SimpleNamespace(geometry_keys={"1": "k7"}, mesh_labels={"k7": "Teapot"})
        link = types.SimpleNamespace(sync=sync)
        saved = (ob._comp_pick_target, ob._changed, ob._log)
        try:
            ob._comp_pick_target, ob._changed, ob._log = (lambda: layer), (lambda: None), (lambda t: None)
            ob._comp_pick(link, {"id": 1, "tag": "Wood Grain", "name": "Teapot"}, "replace")
            self.assertEqual(comp_masks.crypto_names(layer), ["Wood_Grain"])   # the pin name
            layer["pins"]["cryptomatteType"] = 2003
            ob._comp_pick(link, {"id": 1, "tag": "Wood Grain", "name": "Teapot"}, "replace")
            self.assertEqual(comp_masks.crypto_names(layer), ["Teapot (mesh)"])
        finally:
            ob._comp_pick_target, ob._changed, ob._log = saved

    def test_a_solo_matte_layer_shows_itself(self):
        c = comps()                                          # c1l3 is c1l2's matte
        def shown(cs):
            op, _ = compositor.comps_op(comp_stack.solo_applied(cs), [{"name": "Beauty", "id": 0},
                                                                      {"name": "Diffuse", "id": 4}])
            return {e["id"]: e["on"] for e in op["comps"][0]["layers"]}
        self.assertFalse(shown(c)["c1l3"])                   # hidden, as in AE
        c[0]["layers"][2]["solo"] = True
        self.assertTrue(shown(c)["c1l3"])                    # solo: look at the matte

    def test_the_pick_whip_sets_the_track_matte_and_keeps_its_mode(self):
        c = comps()                                          # c1l2 uses c1l3 as a luma matte
        comp_stack.whip(c, "c1l2", "matte", "c1l1")
        self.assertEqual(c[0]["layers"][1]["matte"], {"layer": "c1l1", "mode": "luma"})
        with self.assertRaises(ValueError):
            comp_stack.whip(c, "c1l2", "matte", "c1l2e1")      # an effect can't be a matte
        compositor.new_layer(c[1], "pass", "Beauty")
        with self.assertRaises(ValueError):
            comp_stack.whip(c, "c1l2", "matte", "c2l1")        # another comp
        comp_stack.set_value(c, "c1l2", "mattemode", "Alpha Inverted")
        self.assertEqual(c[0]["layers"][1]["matte"]["mode"], "alpha inverted")
        names = {compositor.layer_text(0, l, detail=False)[2:]: l["id"] for l in c[0]["layers"]}
        other = next(n for n, i in names.items() if i == "c1l4")
        comp_stack.set_value(c, "c1l2", "matte", other)       # the drop-down keeps the mode too
        self.assertEqual(c[0]["layers"][1]["matte"]["mode"], "alpha inverted")
        matte = comp_stack.new_matte(c, "c1l1")
        ids = [l["id"] for l in c[0]["layers"]]
        self.assertEqual(ids.index(matte["id"]), ids.index("c1l1") + 1)   # above it
        self.assertEqual(c[0]["layers"][0]["matte"], {"layer": matte["id"], "mode": "alpha"})
        cols = {col["key"]: col for col in comp_stack.build(c, 0, None, set(), TIME)["columns"]}
        self.assertTrue(cols["matte"]["whip"])


class UndoFollowTest(unittest.TestCase):
    def test_the_live_tick_reads_the_comps_again_twice_a_second(self):
        import octane_bridge as ob
        calls = []
        old = (ob._load_comps, ob._comps, ob._comp_undo_at[0])
        try:
            ob._load_comps = lambda: calls.append(1)
            ob._comps = []
            ob._comp_undo_at[0] = 0.0
            ob._follow_comp_undo(now=10.0)
            ob._follow_comp_undo(now=10.2)       # too soon
            ob._follow_comp_undo(now=10.6)
            self.assertEqual(len(calls), 2)
            ob._comps = None                      # no comps read yet: nothing
            ob._follow_comp_undo(now=20.0)
            self.assertEqual(len(calls), 2)
        finally:
            ob._load_comps, ob._comps, ob._comp_undo_at[0] = old


class DisplayAfterReloadTest(unittest.TestCase):
    def test_a_reloaded_kit_shows_the_comp_again_and_names_what_is_shown(self):
        import tempfile
        import octane_bridge as ob
        from octane_bridge import Exchange
        tmp = tempfile.TemporaryDirectory()
        sent = []

        class Link:
            exchange = Exchange(tmp.name)

            def send(self, op):
                sent.append(op)
        old = (ob._comp_sent[0], ob._display_restored[0], ob._passes)
        try:
            link = Link()
            ob._passes = lambda _l: ([{"id": 0, "name": "Beauty"}, {"id": 2001, "name": "Crypto"},
                                      {"id": 10000, "name": "Comp 1"}], 0)
            ob._display(link, 10000)
            self.assertEqual(sent, [{"op": "display", "id": 10000}])
            ob._display_restored[0] = False       # the kit was reloaded
            ob._comp_sent[0] = None
            ob._restore_display(link, 0)          # comps not sent yet: waits
            self.assertEqual(len(sent), 1)
            ob._comp_sent[0] = "{}"
            ob._restore_display(link, 0)
            self.assertEqual(sent[-1], {"op": "display", "id": 10000})
            ob._restore_display(link, 0)          # once per start
            self.assertEqual(len(sent), 2)
            passes, _ = ob._passes(link)
            self.assertEqual(ob._shown_name(passes, 2001), "Crypto")
            self.assertIsNone(ob._shown_name(passes, 5))
        finally:
            ob._comp_sent[0], ob._display_restored[0], ob._passes = old
            tmp.cleanup()



class DrawMaskTest(unittest.TestCase):
    def test_a_region_drag_draws_a_mask_while_draw_mask_is_on(self):
        import octane_bridge as ob
        layer = {"id": "c1l1", "kind": "pass", "pass": "Beauty"}
        comps_ = [{"id": "c1", "name": "Comp 1", "layers": [layer]}]
        changed, sent = [], []
        old = (ob._load_comps, ob._changed, ob._write_view, ob._need_live, dict(ob._comp_view),
               ob._draw_mask[0])

        class Link:
            def send(self, op):
                sent.append(op)
        try:
            ob._load_comps = lambda: comps_
            ob._changed = lambda: changed.append(1)
            ob._write_view = lambda: None
            ob._need_live = lambda: Link()
            ob._comp_view["selected"] = "c1l1"
            ob.drawMask("true")
            ob.region("0.1", "0.2", "0.5", "0.6")
            mask = layer["masks"][0]
            self.assertEqual((mask["src"], mask["box"]), ("rect", [0.1, 0.2, 0.5, 0.6]))
            self.assertEqual(ob._comp_view["selected"], mask["id"])
            ob.region("0.0", "0.0", "1.0", "0.5")      # the chosen mask takes the new box
            self.assertEqual(len(layer["masks"]), 1)
            self.assertEqual(mask["box"], [0.0, 0.0, 1.0, 0.5])
            self.assertEqual(sent, [])                  # no render region meanwhile
            ob.drawMask("false")
            ob.region("0.1", "0.1", "0.2", "0.2")
            self.assertEqual(sent[-1]["op"], "region")
        finally:
            (ob._load_comps, ob._changed, ob._write_view, ob._need_live, view,
             ob._draw_mask[0]) = old
            ob._comp_view.clear()
            ob._comp_view.update(view)



if __name__ == "__main__":
    unittest.main()
