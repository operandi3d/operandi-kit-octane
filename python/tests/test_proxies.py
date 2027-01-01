# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""ORBX proxies on the Operandi side: inputs as user channels (proxies.py),
the copies the sync asks for, and the proxy command."""
import json
import os
import sys
import tempfile
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from octane_bridge import Exchange, proxies  # noqa: E402
from octane_bridge.sync import Sync  # noqa: E402

REPORT = [{"name": "Paint", "kind": "texture", "default": [0.9, 0.9, 0.8]},
          {"name": "Gloss", "kind": "texture", "default": 0.3},
          {"name": "Wood", "kind": "texture"},
          {"name": "Glass", "kind": "material"},
          {"name": "Steps", "kind": "int", "default": 3},
          {"name": "Lamp on", "kind": "bool", "default": True},
          {"name": "Arm", "kind": "transform"},
          {"name": "Mapping", "kind": "projection"},
          {"name": "Fog", "kind": "medium"},
          {"name": "Bulb", "kind": "geometry"},
          {"name": "Place", "kind": "other"}]
ONE = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]


def mesh(i, **more):
    return dict({"id": i, "world": ONE, "points": [[0, 0, 0], [1, 0, 0], [0, 1, 0]],
                 "polygons": [[0, 1, 2]], "revision": 1}, **more)


class InputsTest(unittest.TestCase):
    def setUp(self):
        self.inputs, self.skipped = proxies.from_report(REPORT)
        self.by = {i["name"]: i for i in self.inputs}

    def held(self, **values):
        """read() of a mesh whose channels hold their start, but `values`."""
        now = {}
        for e in self.inputs:
            start = e["start"] if isinstance(e["start"], list) else [e["start"]]
            now.update(zip(proxies.channels(e), start))
            if e.get("from"):
                now[e["from"]] = ""
        now.update({k.replace("__", "."): v for k, v in values.items()})
        return now.get

    def test_each_kind_gets_its_channel(self):
        self.assertEqual([(i["channel"], i["kind"]) for i in self.inputs], [
            ("orbx_Paint", "color"), ("orbx_Gloss", "float"), ("orbx_Wood", "color"), ("orbx_Glass", "material"),
            ("orbx_Steps", "int"), ("orbx_Lamp_on", "bool"), ("orbx_Arm", "transform"), ("orbx_Mapping", "projection"),
            ("orbx_Fog", "medium"), ("orbx_Bulb", "geometry")])
        self.assertEqual(self.skipped, ["Place"])
        self.assertEqual(proxies.from_report({}), ([], []))

    def test_a_channel_at_its_start_sends_nothing(self):
        for e in self.inputs:
            self.assertIsNone(proxies.wanted(e, self.held()), e["name"])
            self.assertIsNone(proxies.wanted(e, lambda c: None), e["name"])

    def test_changed_channels(self):
        read = self.held(orbx_Paint__G=0.1, orbx_Gloss=0.6, orbx_Glass="Milk", orbx_Steps=4.6, orbx_Lamp_on=0.0)
        self.assertEqual([w for w in (proxies.wanted(e, read) for e in self.inputs) if w], [
            {"name": "Paint", "value": [0.9, 0.1, 0.8]}, {"name": "Gloss", "value": 0.6},
            {"name": "Glass", "material": "Milk"}, {"name": "Steps", "value": 5}, {"name": "Lamp on", "value": False}])

    def test_reading_again_keeps_the_channels(self):
        again, _ = proxies.from_report([{"name": "Glass", "kind": "material"},
                                        {"name": "Paint", "kind": "texture", "default": 0.5},
                                        {"name": "Gloss", "kind": "texture", "default": 0.9}], self.inputs)
        # Paint is a grey value now: another channel, not the old one of another type
        self.assertEqual([i["channel"] for i in again], ["orbx_Glass", "orbx_Paint_2", "orbx_Gloss"])

    def test_values_given_as_text(self):
        self.assertEqual([a.get("value") for _, a in proxies.set_lines(self.by["Paint"], "1, 0.5,0")],
                         [1, 0.5, 0, None])     # and no longer from a material
        self.assertEqual(proxies.set_lines(self.by["Paint"], "Lack:roughness")[0][1],
                         {"name": "orbx_Paint_from", "text": "Lack:roughness"})
        self.assertEqual(proxies.set_lines(self.by["Mapping"], "Box")[0][1]["value"], 2)
        self.assertEqual(proxies.set_lines(self.by["Lamp on"], "off")[0][1]["value"], 0.0)
        with self.assertRaises(ValueError):
            proxies.set_lines(self.by["Paint"], "1,2")

    def test_the_materials_named_alike(self):
        self.assertEqual(proxies.matches(self.inputs, {"glass", "Paint"}), {"Glass": "glass", "Paint": "Paint"})
        inputs, _ = proxies.from_report([{"name": n, "kind": "texture"} for n in (
            "Lack Rot Roughness", "lack_rot", "Lack Rot Farbe", "Lack")])
        self.assertEqual(proxies.matches(inputs, {"Lack Rot"}), {
            "Lack Rot Roughness": "Lack Rot:roughness", "lack_rot": "Lack Rot", "Lack Rot Farbe": "Lack Rot"})

    def test_names_go_from_the_whole_to_the_part(self):
        inputs, _ = proxies.from_report([{"name": n, "kind": k} for n, k in (
            ("body", "texture"), ("body_trim", "texture"), ("body_base", "material"),
            ("body_roughness", "texture"), ("badge", "material"))])
        self.assertEqual(proxies.matches(inputs, {
            "body_white_matt", "body_trim_red", "body_base", "Badge_Chrome", "bodywork"}), {
                "body": "body_white_matt", "body_trim": "body_trim_red", "body_base": "body_base",
                "body_roughness": "body_white_matt:roughness", "badge": "Badge_Chrome"})
        self.assertEqual(proxies.matches(inputs[1:2], {"body"}), {"body_trim": "body"})
        self.assertEqual(proxies.matches(inputs[1:2], {"body_white"}), {})

    def follow(self, inputs, **values):
        """{name: what it gets} on mesh 7 with these channels."""
        inputs, _ = proxies.from_report(inputs)
        held = {c: 0.0 for e in inputs for c in proxies.channels(e)}
        for e in inputs:
            held.update(zip(proxies.channels(e), e["start"] if isinstance(e["start"], list) else [e["start"]]))
        held.update({k.replace("__", "."): v for k, v in values.items()})
        got = proxies.resolve({7: {"file": "/a.orbx", "inputs": inputs}},
                              [{"channel": "7:" + c, "value": v, "state": "static"} for c, v in held.items()])
        return {w.pop("name"): w for w in got[7]["inputs"]}

    def test_an_input_follows_another(self):
        parts = [{"name": "body_base", "kind": "material"}, {"name": "handle", "kind": "texture"},
                 {"name": "hinge", "kind": "material"}, {"name": "body_trim", "kind": "texture",
                                                          "default": [0.9, 0.9, 0.9]}]
        follow = {"orbx_handle_from": "=body", "orbx_hinge": "= body"}
        got = self.follow(parts, orbx_body_trim_from="White", **follow)
        self.assertEqual(got["handle"], {"of": "White", "pin": "color"})
        self.assertEqual(got["hinge"], {"material": "White"})
        got = self.follow(parts, **follow)      # the body's own paint, as the file has it
        self.assertEqual(got["handle"], {"value": [0.9, 0.9, 0.9]})
        self.assertNotIn("body_trim", got)
        self.assertIn("lost", got["hinge"])     # a colour is no material
        got = self.follow(parts, orbx_handle_from="=nothing")
        self.assertEqual(got["handle"], {"lost": "input nothing"})
        got = self.follow(parts, orbx_handle_from="=body", orbx_body_trim_from="=handle")
        self.assertIn("lost", got["handle"])    # in a circle

    def test_rules_for_who_follows(self):
        rules = {"handle": "body", "handle_left": "badge"}
        self.assertEqual([proxies.followed({"name": n}, rules) for n in ("Handle", "handle_right", "handle_left", "cap")],
                         ["body", "body", "badge", None])
        doc = {"file": "/a.orbx", "inputs": [], "follow": rules}
        self.assertEqual(proxies.decode(proxies.encode(doc)), doc)

    def test_what_an_input_can_be_linked_to(self):
        def got(name, **values):
            return proxies.wanted(self.by[name], self.held(**values))
        self.assertEqual(got("Paint", orbx_Paint_from="Lack"), {"name": "Paint", "of": "Lack", "pin": "color"})
        self.assertEqual(got("Gloss", orbx_Gloss_from="Lack:Roughness"), {"name": "Gloss", "of": "Lack", "pin": "roughness"})
        self.assertEqual(got("Wood", orbx_Wood_from="/a/wood.PNG"), {"name": "Wood", "image": "/a/wood.PNG", "grey": False})
        self.assertEqual(got("Fog", orbx_Fog="Mist"), {"name": "Fog", "of": "Mist", "pin": "medium"})
        self.assertEqual(got("Bulb", orbx_Bulb="Bulb E27"), {"name": "Bulb", "geometry": "Bulb E27"})
        self.assertEqual(got("Mapping", orbx_Mapping=2.0, orbx_Mapping_size=0.5),
                         {"name": "Mapping", "projection": 2, "size": 0.5})
        import math
        turned = got("Arm", orbx_Arm_rot__Z=math.pi / 2, orbx_Arm_pos__X=1.0)["matrix"]
        for g, w in zip(sum(turned, []), [0, -1, 0, 1, 1, 0, 0, 0, 0, 0, 1, 0]):
            self.assertAlmostEqual(g, w)

    def test_a_wired_channel_has_the_wires_value(self):
        states = [{"channel": "7:orbx_Gloss", "value": 0.3, "state": "driven"},
                  {"channel": "7:orbx_Steps", "value": 3, "state": "static"}]
        pieces = [{"item": 7, "names": {"driven": "orbx_Gloss", "driver": "pos.X"}, "value": 0.8},
                  {"item": 7, "names": {}, "value": None}]
        self.assertEqual([s["value"] for s in proxies.with_wires(states, pieces)], [0.8, 3])

    def test_keys_for_the_animation_file(self):
        px = {"file": "/l.orbx", "variant": 1}

        def op(v):
            return {"items": [{"proxy": px, "inputs": [{"name": "Gloss", "value": v}, {"name": "Steps", "value": 2},
                                                       {"name": "Paint", "of": "Lack", "pin": "color"}]}]}
        self.assertEqual(proxies.keys(op(0), [op(0), op(1)]), [
            {"proxy": px, "input": "Gloss", "kind": "value", "values": [0, 1]},
            {"proxy": px, "input": "Paint", "kind": "of", "of": "Lack", "pin": "color"}])

    def test_a_keyed_value_at_another_frame(self):
        gloss = dict(self.by["Gloss"])
        del gloss["from"]
        docs = {"7": {"file": "/l.orbx", "inputs": [gloss]}}
        states = [{"channel": "7:orbx_Gloss", "value": 0.3, "state": "animated"}]
        curves = [{"channel": "7:orbx_Gloss", "values": {"10": 0.8}}]
        self.assertEqual(proxies.at_frame(docs, states, curves, 10)["7"],
                         {"file": "/l.orbx", "moving": True, "inputs": [{"name": "Gloss", "value": 0.8}]})


class VariantsTest(unittest.TestCase):
    def test_same_values_share_and_a_change_keeps_the_copy(self):
        v, red, blue = proxies.Variants(), [{"name": "P", "value": [1, 0, 0]}], [{"name": "P", "value": [0, 0, 1]}]
        first = v.assign({"1": ("f", [], ""), "2": ("f", red, ""), "3": ("f", red, ""), "4": ("f", blue, "")})
        self.assertEqual(first["1"], 0)
        self.assertEqual(first["2"], first["3"])
        self.assertEqual(len({first["1"], first["2"], first["4"]}), 3)
        green = [{"name": "P", "value": [0, 1, 0]}]
        self.assertEqual(v.assign({"1": ("f", [], ""), "2": ("f", green, ""), "3": ("f", green, ""),
                                   "4": ("f", blue, "")}), first)
        # one of two leaves: the other keeps the copy
        then = v.assign({"2": ("f", red, ""), "3": ("f", green, "")})
        self.assertNotEqual(then["2"], then["3"])


class SyncTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.file = os.path.join(self.tmp.name, "lamp.orbx")
        with open(self.file, "w") as f:
            f.write("x")
        self.sync = Sync(Exchange(self.tmp.name))

    def give(self, **values):
        self.sync.proxies = {i.strip("m"): {"file": self.file, "moving": False,
                                            "inputs": [{"name": "Paint", "value": v}] if v else []}
                             for i, v in values.items()}

    def sent(self, snap):
        out = {o["op"]: o for o in self.sync.collect(dict({"materials": {}}, **snap))}
        return out, {o["id"]: o.get("proxy") for o in out.get("objects", {}).get("items", [])}

    def test_a_value_goes_without_the_scene(self):
        self.give(m1=[1, 0, 0], m2=None)
        out, px = self.sent({"meshes": [mesh(1), mesh(2), mesh(3)]})
        self.assertEqual((px["1"]["variant"], px["2"].get("variant"), px["3"]), (1, None, None))
        self.assertEqual(out["proxyinputs"]["items"], [
            {"proxy": px["1"], "inputs": [{"name": "Paint", "value": [1, 0, 0]}]}])
        self.assertEqual(self.sync.proxy_ops(), [])
        self.give(m1=[0, 0, 1], m2=None)
        ops = self.sync.proxy_ops()
        self.assertEqual(ops[0]["items"][0]["inputs"][0]["value"], [0, 0, 1])
        # the lamp left as the file has it wants a colour: a copy of its own
        self.give(m1=[0, 0, 1], m2=[0, 1, 0])
        self.assertIsNone(self.sync.proxy_ops())
        out, px = self.sent({"meshes": [mesh(1), mesh(2), mesh(3)]})
        self.assertEqual((px["1"]["variant"], px["2"]["variant"]), (1, 2))
        self.assertEqual(len(out["proxyinputs"]["items"]), 2)

    def test_the_values_of_another_file_wait_for_it(self):
        self.give(m1=[1, 0, 0])
        self.sent({"meshes": [mesh(1)]})
        other = os.path.join(self.tmp.name, "other.orbx")
        with open(other, "w") as f:
            f.write("x")
        self.sync.proxies["1"].update(file=other, inputs=[{"name": "Gloss", "value": 0.2}])
        self.assertIsNone(self.sync.proxy_ops())        # the copy of the first file has no Gloss
        out, px = self.sent({"meshes": [mesh(1)]})
        self.assertEqual(out["proxyinputs"]["items"], [
            {"proxy": px["1"], "inputs": [{"name": "Gloss", "value": 0.2}]}])
        self.assertEqual(px["1"]["file"], other)

    def test_instances_and_copies_have_the_sources_values(self):
        self.give(m1=[1, 0, 0])
        rows = [[[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [x, 0, 0, 1]] for x in (1, 2)]
        out, px = self.sent({"meshes": [mesh(1), mesh(2, instance_of=1)],
                             "scatters": [{"id": 5, "source": 1, "matrices": rows}]})
        self.assertEqual(px["1"], px["2"])
        self.assertEqual(out["scatters"]["items"][0]["proxy"], px["1"])
        self.assertEqual(len(out["proxyinputs"]["items"]), 1)

    def test_names_become_what_octane_has(self):
        self.give(m1=None)
        self.sync.proxies["1"]["inputs"] = [
            {"name": "Paint", "of": "Red Lack", "pin": "color"}, {"name": "Glass", "material": "Hidden"},
            {"name": "Fog", "of": "Nobody", "pin": "medium"}, {"name": "Bulb", "geometry": "Bulb E27"}]
        self.sync.loose_materials = {"Hidden": {"albedo": [0, 1, 0]}}
        snap = {"meshes": [mesh(1), mesh(2, name="Bulb E27", visible=False)], "materials": {"Red Lack": {}}}
        self.assertEqual(self.sync.needs_geometry({"meshes": [
            {"id": 2, "name": "Bulb E27", "visible": False, "revision": 1}]}), [2])
        out = self.sync.collect(snap)
        self.assertEqual([o["tag"] for o in out if o["op"] == "material"], ["Hidden", "Red_Lack"])
        sent = next(o for o in out if o["op"] == "proxyinputs")["items"][0]["inputs"]
        self.assertEqual([(w["name"], w.get("of") or w.get("material") or sorted(w["geometry"])) for w in sent],
                         [("Paint", "Red_Lack"), ("Glass", "Hidden"), ("Bulb", ["file", "key"])])
        self.assertIn("no material Nobody", self.sync.proxy_note)
        self.assertEqual([o["id"] for o in next(o for o in out if o["op"] == "objects")["items"]], ["1"])

    def test_the_material_pins_of_the_plugin(self):
        lxo = {"source": "", "items": [
            {"id": 1, "kind": "cmOctaneMatUniversal", "channels": {},
             "channel_links": [{"to": 2, "to_channel": "Lack", "from": "out"}]},
            {"id": 2, "kind": "mesh", "item": 7, "channels": {"oc_proxyFilename": self.file}}]}
        self.sync.set_plugin(lxo, "scene")
        out = self.sync.collect({"meshes": [mesh(7)], "materials": {}, "lxo_kept": "scene"})
        pin = next(o for o in out if o["op"] == "material" and o["tag"].startswith("proxy-pin-"))
        self.assertEqual(next(o for o in out if o["op"] == "proxyinputs")["items"][0]["inputs"],
                         [{"name": "Lack", "material": pin["tag"]}])

    def test_without_the_file_the_mesh_itself_renders(self):
        self.give(m1=[1, 0, 0])
        os.remove(self.file)
        out, px = self.sent({"meshes": [mesh(1)]})
        self.assertIsNone(px["1"])
        self.assertNotIn("proxyinputs", out)

    def test_a_restarted_octane_gets_all_again(self):
        self.give(m1=[1, 0, 0])
        self.sent({"meshes": [mesh(1)]})
        self.sync.forget()
        out, px = self.sent({"meshes": [mesh(1)]})
        self.assertEqual(px["1"]["variant"], 1)
        self.assertEqual(len(out["proxyinputs"]["items"]), 1)


class CommandTest(unittest.TestCase):
    """The command with a stand-in for Operandi that keeps tags and channels."""

    def setUp(self):
        self.tags, self.channels, self.meshes = {}, {}, {9: "Lamp"}
        fake = types.ModuleType("operandi")
        fake.CommandError = type("CommandError", (Exception,), {})
        fake.items = lambda tag=None, value=None: (
            [{"id": i, "name": n, "kind": "mesh", "selected": i == 9} for i, n in self.meshes.items()] if tag is None
            else [{"id": i, "tags": {k: json.loads(v)}} for (i, k), v in self.tags.items() if k == tag and v])
        fake.tag = lambda item, kind: self.tags.get((item, kind), "")
        fake.set_tag = lambda item, kind, value: self.tags.__setitem__((item, kind), value)
        fake.run, fake.query = self.run_command, self.query
        self._old = sys.modules.get("operandi")
        sys.modules["operandi"] = fake
        import octane_bridge as kit
        from octane_bridge import Live
        self.kit, self.tmp = kit, tempfile.TemporaryDirectory()
        self.file = os.path.join(self.tmp.name, "lamp.orbx")
        open(self.file, "w").close()
        self.materials = []
        scene = types.SimpleNamespace(snapshot=lambda **_: {"meshes": [{"id": 9, "tags": self.materials}]})
        kit._live = Live(scene, Exchange(self.tmp.name))
        self.ops = []
        kit._live.exchange.send = self.ops.append
        kit._live.refresh = lambda *a: self.ops.append("scene")
        kit._proxy_docs, kit._proxy_heard[0] = {}, True

    def tearDown(self):
        self.kit._live, self.kit._proxy_docs = None, {}
        self.kit._proxy_heard[0] = True
        if self._old is None:
            sys.modules.pop("operandi", None)
        else:
            sys.modules["operandi"] = self._old
        self.tmp.cleanup()

    def run_command(self, command, check=True, item=None, **a):
        if command.endswith("userChannelAdd"):
            assert not [c for c in self.channels if c.split(".")[0] == "%s:%s" % (item, a["name"])], a
            for part in {"rgb": proxies.COMPONENTS, "xyz": proxies.AXES}.get(a.get("mode"), ("",)):
                self.channels["%s:%s%s" % (item, a["name"], part)] = "" if a["type"] == "string" else a["default"]
            self.shown = a
        elif command.endswith("userChannelSet"):
            key = "%s:%s" % (item, a["name"])
            assert key in self.channels, key
            self.channels[key] = a["text"] if "text" in a else a["value"]
        elif command.endswith("userChannelRemove"):
            for part in ("",) + proxies.COMPONENTS + proxies.AXES:
                self.channels.pop("%s:%s%s" % (item, a["name"], part), None)
        return True

    def query(self, name, channels="", **_):
        if name == "operandi.shader.tree":
            return {"layers": []}
        return [{"channel": c, "value": self.channels[c], "state": "static"}
                for c in channels.split(",") if c in self.channels]

    def test_from_the_file_to_a_colour_and_away_again(self):
        kit = self.kit
        kit.proxy("file", file=self.file)               # Octane isn't open: the file only
        kit._take_inputs(9, self.file, REPORT)
        self.assertEqual(self.channels["9:orbx_Paint.B"], 0.8)
        kit._follow_proxies(kit._live)
        self.assertEqual(self.ops, ["scene"])
        self.assertEqual(kit._live.sync.proxies["9"]["inputs"], [])
        kit._live.sync.collect({"meshes": [mesh(9)], "materials": {}})
        kit.proxy("set", input="Paint", value="0.6,0.1,0.1")
        kit._follow_proxies(kit._live)
        kit._live.sync.collect({"meshes": [mesh(9)], "materials": {}})
        self.assertEqual(self.ops, ["scene", "scene"])  # its first own copy
        self.channels["9:orbx_Paint.R"] = 0.2           # as a key or the Properties do
        kit._follow_proxies(kit._live)
        self.assertEqual(self.ops[-1][0]["items"][0]["inputs"], [{"name": "Paint", "value": [0.2, 0.1, 0.1]}])
        kit._take_inputs(9, self.file, REPORT)          # Read Inputs keeps the value
        self.assertEqual(self.channels["9:orbx_Paint.R"], 0.2)
        kit.proxy("reset")
        kit._follow_proxies(kit._live)
        self.assertEqual(kit._live.sync.proxies["9"]["inputs"], [])
        with self.assertRaises(sys.modules["operandi"].CommandError):
            kit.proxy("set", input="Nope", value="1")
        kit.proxy("remove")
        self.assertEqual(self.channels, {})
        kit._follow_proxies(kit._live)
        self.assertEqual(kit._live.sync.proxies, {})

    def test_a_duplicate_gets_the_values_and_an_instance_follows(self):
        kit = self.kit
        kit._live.scene = types.SimpleNamespace(snapshot=lambda **_: {"meshes": [
            {"id": 9}, {"id": 10}, {"id": 11}, {"id": 12, "instance_of": 11}]})
        self.meshes.update({10: "Other", 11: "Lamp (2)", 12: "Lamp (3)"})
        for i in (9, 10):
            kit._take_inputs(i, self.file, REPORT)
        self.channels.update({"9:orbx_Gloss": 0.7, "9:orbx_Glass": "Milk", "10:orbx_Gloss": 0.1})
        for i in (11, 12):
            self.tags[(i, proxies.TAG)] = self.tags[(9, proxies.TAG)]
        kit._proxy_new.update({"11", "12"})
        kit._proxy_heard[0] = True
        kit._follow_proxies(kit._live)
        self.assertEqual((self.channels["11:orbx_Gloss"], self.channels["11:orbx_Glass"]), (0.7, "Milk"))
        self.assertNotIn("12:orbx_Gloss", self.channels)
        kit._follow_proxies(kit._live)
        out = kit._live.sync.collect({"meshes": [mesh(11), mesh(12, instance_of=11)], "materials": {}})
        px = [o["proxy"] for o in next(o for o in out if o["op"] == "objects")["items"]]
        self.assertEqual(px[0], px[1])

    def test_channels_and_tag_that_dont_match(self):
        kit = self.kit
        kit._take_inputs(9, self.file, REPORT)
        self.channels["9:orbx_Gloss"] = 0.7
        self.tags.clear()                               # channels left over
        kit._take_inputs(9, self.file, REPORT)
        self.assertEqual(self.channels["9:orbx_Gloss"], 0.3)
        self.channels.clear()                           # a copy with the tag only
        kit._take_inputs(9, self.file, REPORT)
        self.assertEqual(self.channels["9:orbx_Gloss"], 0.3)

    def test_an_input_that_is_gone_loses_its_channel(self):
        self.kit._take_inputs(9, self.file, REPORT)
        self.kit._take_inputs(9, self.file, REPORT[:1])
        self.assertEqual(sorted(self.channels), ["9:orbx_Paint.B", "9:orbx_Paint.G", "9:orbx_Paint.R",
                                                 "9:orbx_Paint_from"])

    def test_a_material_whose_mesh_is_hidden_later(self):
        kit, live = self.kit, self.kit._live
        kit._take_inputs(9, self.file, REPORT)
        self.channels["9:orbx_Glass"] = "Milk"
        live.full = {"meshes": [], "materials": {"Milk": {}}}
        kit._follow_proxies(live)
        self.assertEqual(live.sync.loose_materials, {})
        query = self.query
        sys.modules["operandi"].query = lambda name, **a: (
            {"layers": [{"layer": 1, "tag": "Milk"}, {"layer": 2, "parent": 1, "type": "Material"}]}
            if name == "operandi.shader.tree" else
            [{"channel": "2:roughness", "value": 0.4}] if a.get("layer") == 2 else query(name, **a))
        live.full = {"meshes": [], "materials": {}}     # its last shown mesh was hidden
        kit._proxy_due[0] = 0.0
        self.ops.clear()
        kit._follow_proxies(live)
        self.assertEqual(live.sync.loose_materials["Milk"]["roughness"], 0.4)
        self.assertEqual(self.ops, ["scene"])
        # with an Octane Shading Model
        live.full["kit_layers"] = {"2": {"kit": "octane_bridge", "kind": "octane_bridge.glossyModel",
                                         "version": 1, "values": {"filmwidth": 0.2}}}
        kit._proxy_due[0] = 0.0
        kit._follow_proxies(live)
        milk = live.sync.loose_materials["Milk"]
        self.assertEqual(milk["roughness"], 0.4)
        self.assertEqual(milk["shader"]["kind"], "octane_bridge.glossyModel")
        self.assertNotIn("kit_layer", milk)

    def test_a_file_with_other_values(self):
        self.kit._take_inputs(9, self.file, REPORT)
        self.channels["9:orbx_Gloss"] = 0.7
        self.kit._take_inputs(9, self.file, [{"name": "Paint", "kind": "texture", "default": [0.1, 0.2, 0.3]},
                                             {"name": "Gloss", "kind": "texture", "default": 0.4}])
        # nobody changed the paint: it shows the file's new one; the gloss stays as set
        self.assertEqual([self.channels["9:orbx_Paint" + c] for c in proxies.COMPONENTS], [0.1, 0.2, 0.3])
        self.assertEqual(self.channels["9:orbx_Gloss"], 0.7)
        self.kit.proxy("reset")
        self.assertEqual(self.channels["9:orbx_Gloss"], 0.4)

    def test_a_colour_starts_linked_to_the_material_of_its_name(self):
        self.materials = ["paint", "Glass"]
        self.kit._take_inputs(9, self.file, REPORT)
        self.assertEqual(self.channels["9:orbx_Paint_from"], "paint")
        self.assertEqual(self.channels["9:orbx_Glass"], "")     # a whole material only when asked
        self.kit.proxy("match")
        self.assertEqual(self.channels["9:orbx_Glass"], "Glass")
        self.kit.proxy("set", input="Paint", value="1,0,0")     # a value of its own
        self.assertEqual(self.channels["9:orbx_Paint_from"], "")
        self.kit._take_inputs(9, self.file, REPORT)             # reading again links nothing anew
        self.assertEqual(self.channels["9:orbx_Paint_from"], "")

    def test_inputs_that_follow_by_the_meshs_rule(self):
        self.materials = ["body_white", "handle_grey"]
        report = [{"name": n, "kind": "texture", "default": [1, 1, 1]} for n in ("body", "handle")]
        self.kit.proxy("file", file=self.file)
        self.kit.proxy("follow", input="handle, hinge", value="body")    # before the inputs are known
        self.kit._take_inputs(9, self.file, report)
        self.assertEqual(self.channels["9:orbx_body_from"], "body_white")
        self.assertEqual(self.channels["9:orbx_handle_from"], "=body")
        self.kit.proxy("set", input="handle", value="1,0,0")
        self.assertEqual(self.channels["9:orbx_handle_from"], "")
        self.kit.proxy("match")
        self.assertEqual(self.channels["9:orbx_handle_from"], "=body")
        self.kit.proxy("follow", input="handle", value="")
        self.assertEqual(self.channels["9:orbx_handle_from"], "")
        self.assertEqual(json.loads(self.tags[9, proxies.TAG])["follow"], {"hinge": "body"})


if __name__ == "__main__":
    unittest.main()
