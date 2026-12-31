# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from octane_bridge import comp_time, compositor  # noqa: E402

PASSES = [{"id": 0, "name": "Beauty"}, {"id": 3, "name": "Diffuse"}, {"id": 7, "name": "Reflection"}]
CAMERA = 5      # the render camera's id


class CompositorTest(unittest.TestCase):
    def comp(self):
        comps = []
        compositor.new_comp(comps, "Main")
        c = comps[0]
        compositor.new_layer(c, "pass", "Diffuse")
        compositor.new_layer(c, "pass", "Reflection", "Add", 0.5)
        compositor.new_layer(c, "contrast", amount=0.2)
        return comps

    def test_layers_become_octane_output_aov_layers_bottom_first(self):
        op, missing = compositor.comps_op(self.comp(), PASSES)
        self.assertEqual(missing, [])
        self.assertEqual(op["op"], "comps")
        layers = op["comps"][0]["layers"]
        self.assertEqual([e["nt"] for e in layers], [
            "NT_OUTPUT_AOV_LAYER_BLEND_RENDER_AOV", "NT_OUTPUT_AOV_LAYER_BLEND_RENDER_AOV",
            "NT_OUTPUT_AOV_LAYER_ADJUST_CONTRAST"])
        self.assertEqual(layers[0]["pins"], {"input": 3})
        self.assertEqual((layers[1]["blendName"], layers[1]["opacity"]), ("Add", 0.5))
        self.assertEqual(layers[2]["pins"], {"contrast": 0.2})
        # ids stay with their layers, so Octane keeps their nodes
        self.assertEqual(len({e["id"] for e in layers}), 3)

    def test_a_pass_octane_lacks_is_left_out_and_named(self):
        comps = self.comp()
        compositor.new_layer(comps[0], "pass", "Cryptomatte")
        op, missing = compositor.comps_op(comps, PASSES)
        self.assertEqual(missing, ["Cryptomatte"])
        self.assertEqual(len(op["comps"][0]["layers"]), 3)

    def test_moving_updating_and_describing(self):
        comps = self.comp()
        c = comps[0]
        self.assertEqual(compositor.move_layer(c, 0, 1), 1)
        self.assertEqual(c["layers"][1]["pass"], "Diffuse")
        self.assertEqual(compositor.move_layer(c, 2, 5), 2)
        compositor.update_layer(c["layers"][0], blend="Screen", opacity=3, on=False)
        self.assertEqual((c["layers"][0]["blend"], c["layers"][0]["opacity"]), ("Screen", 1.0))
        compositor.update_layer(c["layers"][0], blend="Nope")
        self.assertEqual(c["layers"][0]["blend"], "Screen")
        with self.assertRaises(ValueError):
            compositor.update_layer(c["layers"][0], kind="nope")
        lines = compositor.describe(comps, 0)
        self.assertEqual(lines[0], "> 1 Main (3 layers)")
        self.assertEqual(lines[1].strip(), "3 Contrast 0.2")       # top first
        self.assertTrue(lines[3].strip().endswith("(off)"))
        self.assertEqual(compositor.describe([]), ["No comps yet: New Comp starts one."])

    def test_comps_keep_in_a_tag_or_a_file(self):
        comps = self.comp()
        text = compositor.encode(comps)
        self.assertTrue(text.startswith("b64:"))
        self.assertFalse(any(c in text for c in " {}\""))
        self.assertEqual(compositor.decode(text), comps)
        self.assertEqual(compositor.decode("garbage"), [])
        tags = {}
        with tempfile.TemporaryDirectory() as d:
            store = compositor.Store(d, lambda i, k: tags.get((i, k), ""),
                                     lambda i, k, v: tags.__setitem__((i, k), v))
            store.save(5, comps)
            self.assertEqual(store.load(5), comps)
            self.assertEqual(store.load(None), [], "a scene without a render camera has none")
            self.assertEqual(compositor.Store(d).load(None), comps, "outside Operandi: the file")
            self.assertEqual(compositor.Store(os.path.join(d, "x")).load(None), [])
            self.assertEqual(store.load(6), [])             # another scene: none of these

    def test_another_scene_brings_its_own_comps(self):
        import octane_bridge as ob
        tags = {}
        with tempfile.TemporaryDirectory() as d:
            store = compositor.Store(d, lambda i, k: tags.get((i, k), ""),
                                     lambda i, k, v: tags.__setitem__((i, k), v))
            camera = [5]
            saved = (ob._store, ob._render_camera, ob._comps, ob._comps_kept[0], ob._comp_index)
            ob._store, ob._render_camera = (lambda: store), (lambda: camera[0])
            try:
                ob._comps, ob._comps_kept[0] = None, None
                store.save(5, self.comp())
                self.assertEqual(len(ob._load_comps()), 1)
                ob._comp_index = 0
                tags.clear()                                    # a new, empty scene
                self.assertEqual(ob._load_comps(), [])
                ob._load_comps().append({"id": "c1", "name": "x", "layers": []})
                self.assertEqual(len(ob._load_comps()), 1)      # in memory until saved
                # back to the scene with comps, then a new one without a camera
                tags.clear()
                store.save(5, self.comp())
                self.assertEqual(len(ob._load_comps()), 1)
                camera[0] = None
                self.assertEqual(ob._load_comps(), [], "no render camera: no comps")
            finally:
                (ob._store, ob._render_camera, ob._comps, ob._comps_kept[0], ob._comp_index) = saved

    def test_new_ids_follow_the_highest(self):
        comps = self.comp()
        compositor.new_comp(comps)
        self.assertEqual(comps[1]["id"], "c2")
        self.assertEqual(comps[1]["name"], "Comp 2")
        compositor.new_layer(comps[1], at=0)
        compositor.new_layer(comps[1], at=0)
        self.assertEqual([l["id"] for l in comps[1]["layers"]], ["c2l2", "c2l1"])


class CompCommandsTest(unittest.TestCase):
    """The kit's comp and compLayer commands, with a stand-in operandi
    module (panel values and the status lines)."""

    def setUp(self):
        import json
        import types
        self.panel = {}
        fake = types.ModuleType("operandi")
        fake.CommandError = type("CommandError", (Exception,), {})
        fake.panel_set = lambda panel, key, value: self.panel.__setitem__(key, value)
        self._old = sys.modules.get("operandi")
        sys.modules["operandi"] = fake
        import octane_bridge as kit
        from octane_bridge import Exchange, Live
        self.kit = kit
        self.tmp = tempfile.TemporaryDirectory()
        kit._live = Live(None, Exchange(self.tmp.name))
        kit._comps = None
        kit._comp_index = 0
        kit._comp_sent[0] = None
        kit._comp_holder[0] = None
        kit._comp_panel["names"] = None
        with open(os.path.join(kit._live.exchange.out, "aovs.json"), "w") as f:
            json.dump({"passes": PASSES, "display": 0}, f)

    def tearDown(self):
        self.kit._live = None
        self.kit._comps = None
        if self._old is None:
            sys.modules.pop("operandi", None)
        else:
            sys.modules["operandi"] = self._old
        self.tmp.cleanup()

    def sent(self):
        import json
        ex = self.kit._live.exchange
        out = []
        for name in sorted(os.listdir(ex.inbox)):
            with open(os.path.join(ex.inbox, name)) as f:
                out += json.load(f)["ops"]
        return out

    def test_panel_buttons_build_a_comp(self):
        kit = self.kit
        kit.comp("new", comp="1")
        # the panel's values: choice indices and percent
        kit.compLayer("add", comp="1", layer="1", kind="0", renderPass="Reflection",
                      blend="1", opacity="50.0", amount="0.0")
        kit.compLayer("add", comp="1", kind="4", amount="1.2")
        kit.compLayer("down", comp="1", layer="3")
        kit.compLayer("update", comp="1", layer="2", kind="", renderPass="", blend="3",
                      opacity="", amount="1.5")
        kit.comp("show", comp="1")
        ops = self.sent()
        last = [o for o in ops if o["op"] == "comps"][-1]
        layers = last["comps"][0]["layers"]
        self.assertEqual([e["nt"].rsplit("_", 1)[-1] for e in layers],
                         ["AOV", "SATURATION", "AOV"])
        self.assertEqual(layers[1]["pins"], {"saturation": 1.5})
        self.assertEqual((layers[2]["pins"]["input"], layers[2]["blendName"],
                          layers[2]["opacity"]), (7, "Add", 0.5))
        self.assertEqual(ops[-1], {"op": "display", "id": 10000})
        self.assertIn("1 Comp 1 (3 layers)", self.panel["status"])
        self.assertEqual(self.panel["layer"], 2)
        # kept in the bridge folder (no render camera here)
        self.assertTrue(os.path.isfile(os.path.join(kit._live.exchange.root, "comps.json")))

    def test_effects_masks_and_track_mattes_from_the_panel(self):
        kit = self.kit
        kit.comp("new", comp="1")
        kit.compLayer("add", comp="1", kind="0", renderPass="Reflection", blend="1", opacity="100.0")
        kit.compLayer("add", comp="1", kind=str(compositor.KIND_NAMES.index("cryptomatte")))
        kit.compLayer("effect", comp="1", layer="2", kind=str(compositor.KIND_NAMES.index("bloom")))
        kit.compLayer("pin", comp="1", layer="3", pin="cryptomatteMattes", pinValue="Car")
        kit.compLayer("matte", comp="1", layer="2", matte="3", matteMode="2")
        kit.compMask("add", comp="1", layer="2", source="0", maskMode="1", cryptoType="1",
                     mattes="Wheel, Rim", maskOpacity="100.0", box="0.25 0.25 0.75 0.75")
        kit.compMask("add", comp="1", layer="2", source="2", maskMode="0", box="0.1 0.1 0.9 0.9")
        kit.compMask("pick", comp="1", layer="2", mask="1", pickName="Tyre", how="1")
        last = [o for o in self.sent() if o["op"] == "comps"][-1]
        elems = last["comps"][0]["layers"]
        self.assertFalse(elems[2]["on"])                      # the matte layer
        kids = [c["nt"].replace("NT_OUTPUT_AOV_LAYER_", "") for c in elems[1]["children"]]
        self.assertEqual(kids, ["MASK_WITH_LAYERS", "MASK_WITH_LAYERS", "ADD_BLOOM"])
        self.assertEqual(elems[1]["children"][0]["pins"]["maskChannel"], 8)     # luma
        masks = elems[1]["children"][1]["children"]
        self.assertEqual(masks[0]["pins"], {"cryptomatteType": 2008, "cryptomatteMattes": "Wheel\nRim\nTyre"})
        self.assertTrue(os.path.isfile(masks[1]["texFile"]))
        with self.assertRaises(Exception):
            kit.compMask("pick", comp="1", layer="2", mask="2", pickName="Tyre")
        kit.compMask("remove", comp="1", layer="2", mask="2")
        kit.compLayer("uneffect", comp="1", layer="2", effect="1")
        self.assertIn("mask Cryptomatte Wheel, Rim, Tyre (subtract)", self.panel["status"])

    def test_without_comps_layers_are_refused(self):
        with self.assertRaises(Exception):
            self.kit.compLayer("add")
        self.kit.comp("types")
        self.assertEqual(self.sent()[-1], {"op": "complayertypes"})


class CompTimeTest(unittest.TestCase):
    def comps(self):
        comps = []
        compositor.new_comp(comps, "Main")
        compositor.new_layer(comps[0], "pass", "Diffuse", opacity=1.0)
        compositor.new_layer(comps[0], "brightness", amount=0.5)
        return comps

    def test_keys_and_ranges_at_a_frame(self):
        comps = self.comps()
        a, b = comps[0]["layers"]
        a["keys"] = ["opacity"]
        comp_time.set_range(b, "10", "20")
        self.assertTrue(comp_time.timed(comps))
        at = comp_time.at_time(comps, 5, {"c1l1_opacity": 0.25})
        self.assertEqual(at[0]["layers"][0]["opacity"], 0.25)
        self.assertFalse(at[0]["layers"][1]["on"])          # before its range
        self.assertTrue(comp_time.at_time(comps, 15, {})[0]["layers"][1]["on"])
        self.assertEqual(comps[0]["layers"][0]["opacity"], 1.0)   # the stored comps stay
        comp_time.set_range(b, "", None)
        self.assertEqual((b.get("start"), b["end"]), (None, 20.0))
        self.assertIn("[..20]", compositor.layer_text(1, b))
        self.assertNotIn("[", compositor.comps_op(comps, PASSES)[0]["comps"][0]["layers"][1]["name"])

    def test_the_anim_query_answer(self):
        answer = {"frame": 12, "channels": [
            {"channel": "7:c1l1_opacity", "now": 0.4, "values": {"0": 0.0, "24": 1.0}},
            {"channel": "8:pos.X", "now": 3.0, "values": {}}]}
        frame, now, at = comp_time.read_query(answer, 7)
        self.assertEqual((frame, now), (12, {"c1l1_opacity": 0.4}))
        self.assertEqual(comp_time.values_at(at, 24), {"c1l1_opacity": 1.0})
        self.assertEqual(comp_time.read_query(None, 7), (None, {}, {}))


class CompKeysTest(CompCommandsTest):
    """Keys on a layer's values: user channels on the render
    camera, read back at the current time."""

    def setUp(self):
        super().setUp()
        fake = sys.modules["operandi"]
        self.lines = []
        self.items = [{"id": CAMERA, "name": "Camera", "selected": False}]
        p = mock.patch.object(self.kit, "_render_camera", lambda: CAMERA)
        p.start()
        self.addCleanup(p.stop)
        self.tags = {}
        self.now = {}
        self.frame = 0

        def run(command, check=True, **args):
            self.lines.append((command, args))
            return True

        def items(tag=None, value=None):
            if tag is None:
                return list(self.items)
            return [i for i in self.items if (i["id"], tag) in self.tags]

        def query(command, **args):
            self.assertEqual(command, "operandi.anim.query")
            chans = [{"channel": "%s:%s" % (args["item"], k), "now": v, "values": {}}
                     for k, v in self.now.items()]
            return {"frame": self.frame, "channels": chans}

        fake.run = run
        fake.panel_choices = lambda panel, key, names: None
        fake.items = items
        fake.query = query
        fake.set_tag = lambda item, kind, value: self.tags.__setitem__((item, kind), value)
        fake.set_key = lambda item, *names: self.lines.append(("key", {"item": item, "names": names}))

    def test_a_keyed_value_follows_operandi_time(self):
        kit = self.kit
        kit.comp("new")
        kit.compLayer("key", layer="1", value="0")
        added = [a for c, a in self.lines if c == "operandi.rig.userChannelAdd"]
        self.assertEqual(added, [{"item": CAMERA, "name": "c1l1_opacity", "type": "float",
                                  "default": 1.0, "min": 0.0, "max": 1.0}])
        self.assertIn(("key", {"item": CAMERA, "names": ("c1l1_opacity",)}), self.lines)
        self.assertEqual(kit._comps[0]["layers"][0]["keys"], ["opacity"])
        # time moves: the tick sends the comps with the value now
        self.now = {"c1l1_opacity": 0.3}
        kit._send_comps(kit._live, quiet=True)
        last = [o for o in self.sent() if o["op"] == "comps"][-1]
        self.assertEqual(last["comps"][0]["layers"][0]["opacity"], 0.3)
        count = len(self.sent())
        kit._send_comps(kit._live, quiet=True)            # nothing changed: nothing sent
        self.assertEqual(len(self.sent()), count)
        # a change in the panel keys it at the current time
        kit.compLayer("update", layer="1", opacity="80")
        self.assertIn(("operandi.rig.userChannelSet", {"item": CAMERA, "name": "c1l1_opacity", "value": 0.8}),
                      self.lines)
        # removing the keys keeps the value now
        kit.compLayer("unkey", layer="1", value="opacity")
        self.assertNotIn("keys", kit._comps[0]["layers"][0])
        self.assertEqual(kit._comps[0]["layers"][0]["opacity"], 0.3)
        self.assertIn(("operandi.rig.userChannelRemove", {"item": CAMERA, "name": "c1l1_opacity"}),
                      [(c, a) for c, a in self.lines])

    def test_no_item_is_added_and_a_deleted_comp_takes_its_channels_along(self):
        kit = self.kit
        kit.comp("new")
        kit.compLayer("key", layer="1", value="0")
        kit.comp("delete")
        self.assertIn(("operandi.rig.userChannelRemove", {"item": CAMERA, "name": "c1l1_opacity"}), self.lines)
        self.assertNotIn("item.create", [c for c, _ in self.lines])

    def test_keys_need_a_render_camera(self):
        kit = self.kit
        with mock.patch.object(kit, "_render_camera", lambda: None):
            with self.assertRaises(sys.modules["operandi"].CommandError):
                kit._comp_holder_id(create=True)
            self.assertIsNone(kit._comp_holder_id())

    def test_a_render_has_the_look_while_the_live_picture_is_without(self):
        kit = self.kit
        before = kit._comp_view["before"]
        self.addCleanup(lambda: kit._comp_view.update(before=before))
        kit.comp("new")
        kit.compLayer("add", kind="contrast", amount="0.2")
        kit._comp_view["before"] = False
        self.assertEqual(kit._comps_by_frame(kit._live, [1]), {})       # Octane has them as they are
        kit._comp_view["before"] = True
        kit._send_comps(kit._live, quiet=True)
        live = [o for o in self.sent() if o["op"] == "comps"][-1]
        self.assertFalse(live["comps"][0]["layers"][1]["on"])
        self.assertTrue(kit._comps_by_frame(kit._live, [1])[1][0]["comps"][0]["layers"][1]["on"])

    def test_a_layer_range_and_the_pass_drop_down(self):
        kit = self.kit
        kit._sync_comp_panel(PASSES)
        kit.comp("new")
        kit.compLayer("add", kind="0", renderPass="2")     # the drop-down's index
        self.assertEqual(kit._comps[0]["layers"][1]["pass"], "Reflection")
        kit.compLayer("range", layer="2", start="10", end="")
        self.frame = 4
        kit._send_comps(kit._live, quiet=True)
        last = [o for o in self.sent() if o["op"] == "comps"][-1]
        self.assertFalse(last["comps"][0]["layers"][1]["on"])
        kit.comp("timeline")
        self.assertIn(("select.item", {"item": CAMERA}), self.lines)
        self.assertIn(("operandi.panel.popover", {"panel": "graphEditor"}), self.lines)


class PrecompTest(unittest.TestCase):
    def test_a_comp_goes_into_another_as_a_layer_group_but_never_into_itself(self):
        from octane_bridge import compositor as cx
        comps = []
        a = comps[cx.new_comp(comps)]
        cx.new_layer(a, "pass", "Beauty")
        b = comps[cx.new_comp(comps)]
        cx.new_layer(b, "pass", "Diffuse")
        at = cx.new_precomp(comps, b, a)
        pre = b["layers"][at]
        self.assertEqual((pre["kind"], pre["comp"], pre["pass"]), ("comp", a["id"], a["name"]))
        with self.assertRaises(ValueError):
            cx.new_precomp(comps, a, b)                 # b holds a already
        with self.assertRaises(ValueError):
            cx.new_precomp(comps, a, a)
        passes = [{"id": 0, "name": "Beauty"}, {"id": 3, "name": "Diffuse"}]
        op, missing = cx.comps_op(comps, passes)
        group = op["comps"][1]["layers"][-1]
        self.assertEqual(group["nt"], cx.P + "BLEND_LAYERS")
        self.assertEqual([e["id"] for e in group["children"]], [a["layers"][0]["id"] + "@" + pre["id"]])
        self.assertEqual(missing, [])
        cx.rename_comp(comps, a, "Shot")
        self.assertEqual(pre["pass"], "Shot")



if __name__ == "__main__":
    unittest.main()
