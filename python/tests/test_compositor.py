# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Leonard Billeke
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from octane_bridge import compositor  # noqa: E402

PASSES = [{"id": 0, "name": "Beauty"}, {"id": 3, "name": "Diffuse"}, {"id": 7, "name": "Reflection"}]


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
            self.assertEqual(store.load(None), comps)       # the file
            self.assertEqual(compositor.Store(os.path.join(d, "x")).load(None), [])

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

    def test_without_comps_layers_are_refused(self):
        with self.assertRaises(Exception):
            self.kit.compLayer("add")
        self.kit.comp("types")
        self.assertEqual(self.sent()[-1], {"op": "complayertypes"})


if __name__ == "__main__":
    unittest.main()
