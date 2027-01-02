# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""The service's side of ORBX proxies: its own Lua code against a small
stand-in for Octane (fake_octane.lua). Needs lupa, skipped without it.
Octane itself is not tested here."""
import json
import os
import tempfile
import unittest

try:
    from lupa import lua54
except ImportError:
    lua54 = None

HERE = os.path.dirname(__file__)
SERVICE = os.path.join(HERE, "..", "..", "octane", "OperandiLiveBridge_service.lua")

# a lamp: a node graph with the inputs Paint (a colour), Gloss (a grey
# value), Glass (a material), On and a transform; and one with its inputs at
# the top of the file
FILES = """
local function value(lk, nt, v)
  local n = NODE{ type = nt, name = "v", pinOwnerNode = lk, pinOwnerIx = 1 }
  if v ~= nil then n:setAttribute("value", v) end
end
FILES["/lamp.orbx"] = function(g)
  local lamp = GRAPH{ type = "graph", name = "Lamp", graphOwner = g }
  local paint = NODE{ type = "NT_IN_TEXTURE", name = "Paint", graphOwner = lamp }
  local gloss = NODE{ type = "NT_IN_TEXTURE", name = "Gloss", graphOwner = lamp }
  local glass = NODE{ type = "NT_IN_MATERIAL", name = "Glass", graphOwner = lamp }
  local place = NODE{ type = "NT_IN_TRANSFORM", name = "Place", graphOwner = lamp }
  value(paint, "NT_TEX_RGB", { 0.9, 0.9, 0.8 }); value(gloss, "NT_TEX_FLOAT", 0.3)
  local own = NODE{ type = "NT_MAT_DIFFUSE", name = "own glass", graphOwner = g }
  glass:connectTo("input", own)
  local mat = NODE{ type = "NT_MAT_UNIVERSAL", name = "paint", graphOwner = lamp }
  mat:connectTo("albedo", paint); mat:connectTo("roughness", gloss)
  local mesh = NODE{ type = "NT_GEO_MESH", name = "body", graphOwner = lamp }
  mesh:connectTo("Paint", mat)
  local out = NODE{ type = "NT_OUT_GEOMETRY", name = "Lamp", graphOwner = lamp }
  out.links[1] = mesh
end
FILES["/flat.orbx"] = function(g)
  local paint = NODE{ type = "NT_IN_TEXTURE", name = "Paint", graphOwner = g }
  local also = NODE{ type = "NT_IN_TEXTURE", name = "Paint", graphOwner = g }
  local on = NODE{ type = "NT_IN_BOOL", name = "On", graphOwner = g }
  value(paint, "NT_TEX_RGB", { 0.1, 0.2, 0.3 }); value(also, "NT_TEX_IMAGE"); value(on, "NT_BOOL", true)
  local mat = NODE{ type = "NT_MAT_UNIVERSAL", name = "paint", graphOwner = g }
  mat:connectTo("albedo", paint)
  local mesh = NODE{ type = "NT_GEO_MESH", name = "body", graphOwner = g }
  mesh:connectTo("Paint", mat)
end
"""


FILES += """
-- every other kind of input, on nodes that show what arrives
FILES["/all.orbx"] = function(g)
  local function input(kind, name) return NODE{ type = "NT_IN_" .. kind, name = name, graphOwner = g } end
  local place, proj = input("TRANSFORM", "Arm"), input("PROJECTION", "Mapping")
  input("MEDIUM", "Fog"); input("EMISSION", "Glow")
  local bulb = input("GEOMETRY", "Bulb")
  local t3 = NODE{ type = "NT_TRANSFORM_3D", name = "t", pinOwnerNode = place, pinOwnerIx = 1 }
  t3:setPinValue("translation", { 1, 2, 3 }); t3:setPinValue("rotation", { 0, 90, 0 }); t3:setPinValue("scale", { 2, 2, 2 })
  local put = NODE{ type = "NT_GEO_PLACEMENT", name = "arm", graphOwner = g }
  put:connectTo("transform", place); put:connectTo("geometry", bulb)
  local out = NODE{ type = "NT_OUT_GEOMETRY", name = "Out", graphOwner = g }
  out.links[1] = put
end
"""


@unittest.skipIf(lua54 is None, "needs lupa")
class ProxyServiceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.lua = lua54.LuaRuntime()
        g = self.lua.globals()
        g.TEMP = self.tmp.name
        self.out = os.path.join(self.tmp.name, "OperandiLiveBridge", "out")
        os.makedirs(self.out)
        env = {k: os.environ.pop(k, None) for k in ("OPERANDI_OCTANE_DIR", "LOCALAPPDATA")}
        self.addCleanup(lambda: os.environ.update({k: v for k, v in env.items() if v is not None}))
        g.ENCODE = lambda t: json.dumps(self.plain(t), sort_keys=True)
        g.DECODE = lambda s: self.table(json.loads(s))
        with open(os.path.join(HERE, "fake_octane.lua"), encoding="utf-8") as f:
            self.lua.execute(f.read())
        self.lua.execute(FILES)
        self.load()

    def tearDown(self):
        self.tmp.cleanup()

    def load(self):
        with open(SERVICE, encoding="utf-8") as f:
            text = f.read()
        head, _, _ = text.rpartition("return SVC")
        self.lua.globals().SERVICE = self.lua.execute(
            head + "return { OPS = OPS, S = S, SVC = SVC, names = applyNames }")

    def plain(self, t):
        if lua54.lua_type(t) != "table":
            return t
        keys = list(t.keys())
        if keys and all(isinstance(k, int) for k in keys):
            return [self.plain(t[k]) for k in sorted(keys)]
        return {str(k): self.plain(t[k]) for k in keys}

    def table(self, v):
        if isinstance(v, dict):
            return self.lua.table_from({k: self.table(x) for k, x in v.items()})
        if isinstance(v, list):
            return self.lua.table_from([self.table(x) for x in v])
        return v

    def send(self, *ops):
        for op in ops:
            self.lua.globals().SERVICE.OPS[op["op"]](self.table(op))
        self.lua.globals().SERVICE.names()
        errors = self.plain(self.lua.globals().SERVICE.S.errors) or []
        self.lua.execute("SERVICE.S.errors = {}")
        for k in list(self.lua.globals().SERVICE.S.errors.keys()):
            del self.lua.globals().SERVICE.S.errors[k]
        return [e if isinstance(e, str) else json.dumps(e) for e in (errors.values() if isinstance(errors, dict) else errors)]

    def pin(self, node, pin, value=None):
        """A pin's value on the node of that name; sets it when given."""
        return self.plain(self.lua.eval("""function(name, pin, v)
          for _, x in ipairs(octane.project.getSceneGraph().items) do
            if x.name == name then
              if v ~= nil then x:setPinValue(pin, v) end
              return x:getPinValue(pin)
            end
          end
          return "no " .. name
        end""")(node, pin, value))

    def test_a_light_setting_taken_away_goes_back_to_octanes(self):
        def light(emission, pins):
            return {"op": "lights", "items": [{
                "id": "7", "kind": "QUAD", "matrix": [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0]], "size": [1, 1],
                "color": [1, 1, 1], "emission": dict({"power": 5.0}, **emission), "pins": pins}]}
        self.assertEqual(self.send(light({}, {})), [])
        em, node = "Operandi lightem 7", "Operandi light 7"
        # what Octane's new nodes hold (the stand-in has no defaults)
        self.pin(em, "lightPassId", 1)
        self.pin(node, "analyticLightFalloffRadius", 100000.0)
        for _ in range(2):      # undone and set again
            self.send(light({"lightPassId": 7}, {"analyticLightFalloffRadius": 3.0}))
            self.send(light({"lightPassId": 9}, {"analyticLightFalloffRadius": 3.0}))
            self.assertEqual((self.pin(em, "lightPassId"), self.pin(node, "analyticLightFalloffRadius")), (9, 3.0))
            self.send(light({}, {}))
            self.assertEqual((self.pin(em, "lightPassId"), self.pin(node, "analyticLightFalloffRadius")),
                             (1, 100000.0))
            self.assertEqual(self.pin(em, "power"), 5.0)

    def test_the_environments_image_turns_by_half(self):
        picture = os.path.join(self.tmp.name, "sky.hdr")
        with open(picture, "wb") as f:
            f.write(b"x" * 20)
        sky = self.lua.eval("""function(path)
          local t = SERVICE.SVC.skyImage(path)
          if not t then return nil end
          return t.attrs.file, t:getInputNode("transform").attrs.matrix[1][4]
        end""")
        self.assertEqual(sky(picture), (picture, 0.5))
        self.assertIsNone(sky(picture + ".gone"))
        self.assertIn("left out", str(self.send()))
        self.assertEqual(sky(picture), (picture, 0.5))
        sky(None)
        self.assertEqual(self.pin("Operandi sky image", "transform"), "no Operandi sky image")

    def objects(self, *items):
        return {"op": "objects", "items": [
            {"id": i, "key": "k", "file": "k.obj", "matrix": [[1, 0, 0, 0]], "proxy": p} for i, p in items]}

    def paint(self, obj, pin="albedo"):
        """What renders on a pin of the paint material of object `obj`."""
        return self.plain(self.lua.eval("""function(name, pin)
          local n
          for _, x in ipairs(octane.project.getSceneGraph().items) do if x.name == name then n = x end end
          n = n:getInputNode("geometry")
          while n.linker or n.type == "NT_GEO_GROUP" do n = n:getInputNodeIx(1) end
          local m = n:getInputNode("Paint")
          while m.linker do m = m:getInputNodeIx(1) end
          local t = m:getInputNode(pin)
          while t and t.linker do t = t:getInputNodeIx(1) end
          if not t then return "nothing" end
          return t.attrs.value or t.type
        end""")("Operandi obj " + obj, pin))

    def info(self, path):
        self.assertEqual(self.send({"op": "proxyinfo", "gen": 5, "file": path}), [])
        with open(os.path.join(self.out, "proxy_inputs.json"), encoding="utf-8") as f:
            return json.load(f)

    def test_a_lights_settings_take_keys_on_their_nodes(self):
        self.assertEqual(self.send({"op": "lights", "items": [
            {"id": "7", "kind": "QUAD", "matrix": [[1, 0, 0, 0]], "size": [1, 1], "spread": 90.0,
             "emission": {"power": 1.0, "doubleSided": False}, "layer": {"general_visibility": 1.0}}]}), [])
        with open(os.path.join(self.tmp.name, "OperandiLiveBridge", "anim.json"), "w", encoding="utf-8") as f:
            json.dump({"times": [0.0, 0.5], "fps": 24.0, "lights": {"7": {"pins": {
                "light": {"analyticLightSpreadAngle": [90.0, 20.0]}, "em": {"doubleSided": [0.0, 1.0]},
                "layer": {"general_visibility": [1.0, 0.0]}}}}}, f)
        self.assertEqual(self.send({"op": "animate", "file": "anim.json"}), [])
        self.assertEqual(self.plain(self.lua.eval("SERVICE.S.liveAnim.failed")), {})
        keyed = self.plain(self.lua.eval("""function()
          local out = {}
          for _, n in ipairs(octane.project.getSceneGraph().items) do
            for i, v in pairs(n.links) do if v.anim then out[n.pins[i][1]] = v.anim.values end end
          end
          return out
        end""")())
        self.assertEqual(keyed, {"analyticLightSpreadAngle": [90.0, 20.0], "doubleSided": [0.0, 1.0],
                                 "general_visibility": [1.0, 0.0]})

    def test_the_inputs_of_a_file_are_listed(self):
        doc = self.info("/lamp.orbx")
        self.assertEqual((doc["gen"], doc.get("error")), (5, None))
        self.assertEqual([(i["name"], i["kind"], i.get("default")) for i in doc["inputs"]], [
            ("Paint", "texture", [0.9, 0.9, 0.8]), ("Gloss", "texture", 0.3), ("Glass", "material", None),
            ("Place", "transform", None)])
        doc = self.info("/flat.orbx")
        self.assertEqual([(i["name"], i["kind"], i.get("default")) for i in doc["inputs"]], [
            ("Paint", "texture", [0.1, 0.2, 0.3]), ("Paint 2", "texture", None), ("On", "bool", True)])
        self.assertIn("missing", self.info("/gone.orbx")["error"])

    def test_two_lamps_in_two_colours_and_back(self):
        for path, start in (("/lamp.orbx", [0.9, 0.9, 0.8]), ("/flat.orbx", [0.1, 0.2, 0.3])):
            with self.subTest(path):
                a, b = {"file": path}, {"file": path, "variant": 1}
                red = {"op": "proxyinputs", "items": [{"proxy": b, "inputs": [{"name": "Paint", "value": [1, 0, 0]}]}]}
                self.assertEqual(self.send(self.objects(("1", a), ("2", b)), red), [])
                self.assertEqual((self.paint("1"), self.paint("2")), (start, [1, 0, 0]))
                before = self.lua.globals().IMPORTS
                blue = json.loads(json.dumps(red).replace("[1, 0, 0]", "[0, 0, 1]"))
                self.assertEqual(self.send(blue), [])
                self.assertEqual((self.paint("1"), self.paint("2")), (start, [0, 0, 1]))
                back = {"op": "proxyinputs", "items": [{"proxy": b, "inputs": []}]}
                self.assertEqual(self.send(back), [])
                self.assertEqual(self.paint("2"), start)
                self.assertEqual(self.send(red), [])
                self.assertEqual(self.paint("2"), [1, 0, 0])
                self.assertEqual(self.lua.globals().IMPORTS, before)    # values only, no file
                self.assertEqual(self.send(self.objects()), [])

    def test_a_grey_value_and_an_unknown_input(self):
        px = {"file": "/lamp.orbx", "variant": 1}
        errors = self.send(self.objects(("1", px)), {"op": "proxyinputs", "items": [
            {"proxy": px, "inputs": [{"name": "Gloss", "value": 0.7}, {"name": "Nope", "value": 1}]}]})
        self.assertEqual(self.paint("1", "roughness"), 0.7)
        self.assertEqual(len(errors), 1)
        self.assertIn("without input Nope", errors[0])

    def glass(self):
        return self.lua.eval("""function()
          for _, g in ipairs(octane.project.getSceneGraph().items) do
            for _, l in ipairs(g.items) do if l.name == "Lamp" then
              for _, x in ipairs(l.items) do if x.name == "Glass" then
                local n = x:getInputNodeIx(1)
                while n.linker do n = n:getInputNodeIx(1) end
                return n.name
              end end
            end end
          end
        end""")()

    def test_a_material_follows_when_it_is_made_anew(self):
        px = {"file": "/lamp.orbx", "variant": 1}
        use = {"op": "proxyinputs", "items": [{"proxy": px, "inputs": [{"name": "Glass", "material": "Milk"}]}]}
        self.assertEqual(self.send(self.objects(("1", px)), use), [])
        self.assertEqual(self.glass(), "Operandi mat Milk")
        # another material type: the service destroys the node and makes a new one
        self.assertEqual(self.send({"op": "material", "tag": "Milk", "kind": "universal", "nt": "NT_MAT_DIFFUSE",
                                    "colorPin": "diffuse", "albedo": [1, 1, 1]}), [])
        self.assertEqual(self.glass(), "Operandi mat Milk")
        self.assertEqual(self.send(dict(use, items=[{"proxy": px, "inputs": []}])), [])
        self.assertEqual(self.glass(), "own glass")

    def source(self, name):
        """The node that feeds the input `name` of the only proxy."""
        return self.lua.eval("""function(name)
          for _, g in ipairs(octane.project.getSceneGraph().items) do
            if g.name:match("^Operandi proxy ") then
              for _, e in ipairs(SERVICE.SVC.proxyInputs(g)) do
                if e.name == name then
                  local n = e.node:getInputNodeIx(1)
                  while n and n.linker do n = n:getInputNodeIx(1) end
                  return n
                end
              end
            end
          end
        end""")(name)

    def inputs(self, px, *inputs):
        return {"op": "proxyinputs", "items": [{"proxy": px, "inputs": list(inputs)}]}

    def leftovers(self):
        return [n.name for n in self.lua.eval("octane.project.getSceneGraph().items").values()
                if n.name.endswith(" set")]

    def test_a_colour_from_a_material(self):
        px = {"file": "/lamp.orbx", "variant": 1}
        material = {"op": "material", "tag": "Lack", "kind": "universal", "albedo": [1, 0, 0], "roughness": 0.4}
        self.assertEqual(self.send(material, self.objects(("1", px)), self.inputs(
            px, {"name": "Paint", "of": "Lack", "pin": "color"},
            {"name": "Gloss", "of": "Lack", "pin": "roughness"})), [])
        self.assertEqual((self.paint("1"), self.paint("1", "roughness")), ([1, 0, 0], 0.4))
        self.assertEqual(self.send(dict(material, albedo=[0, 1, 0])), [])    # follows
        self.assertEqual(self.paint("1"), [0, 1, 0])
        # another type of material, whose colour has another name
        self.assertEqual(self.send(dict(material, nt="NT_MAT_DIFFUSE", colorPin="diffuse", albedo=[0, 0, 1])), [])
        self.assertEqual(self.paint("1"), [0, 0, 1])
        self.assertEqual(self.send(self.inputs(px)), [])
        self.assertEqual((self.paint("1"), self.paint("1", "roughness")), ([0.9, 0.9, 0.8], 0.3))
        self.assertEqual(self.leftovers(), [])

    def test_an_image_from_a_file_and_from_a_material(self):
        px = {"file": "/lamp.orbx", "variant": 1}
        wood = os.path.join(self.tmp.name, "wood.png")
        with open(wood, "w") as f:
            f.write("an image")
        self.assertEqual(self.send(self.objects(("1", px)), self.inputs(px, {"name": "Paint", "image": wood})), [])
        self.assertEqual(self.source("Paint").attrs.file, wood)
        self.assertEqual(self.send({"op": "material", "tag": "Wood", "kind": "universal", "albedoTex": wood},
                                   self.inputs(px, {"name": "Paint", "of": "Wood", "pin": "color"})), [])
        self.assertEqual(self.source("Paint").attrs.file, wood)

    def test_the_other_kinds(self):
        px = {"file": "/all.orbx", "variant": 1}
        turn = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 1]]            # 1 m along its own Z
        glow = {"op": "material", "tag": "Hot", "kind": "universal", "emission": {"power": 5, "color": [1, 1, 1]}}
        bulb = {"key": "b", "file": "b.obj"}
        self.assertEqual([i["kind"] for i in self.info("/all.orbx")["inputs"]],
                         ["transform", "projection", "medium", "emission", "geometry"])
        self.assertEqual(self.send(glow, self.objects(("1", px)), self.inputs(
            px, {"name": "Arm", "matrix": turn}, {"name": "Mapping", "projection": 2, "size": 0.5},
            {"name": "Glow", "of": "Hot", "pin": "emission"}, {"name": "Bulb", "geometry": bulb})), [])
        got = self.plain(self.source("Arm").attrs.matrix)
        # the file's own: twice the size, turned 90 degrees about Y, at 1 2 3
        want = [[0, 0, 2, 3], [0, 2, 0, 2], [-2, 0, 0, 3]]
        for g, w in zip(sum(got, []), sum(want, [])):
            self.assertAlmostEqual(g, w)
        self.assertEqual(self.source("Mapping").type, "NT_PROJ_BOX")
        self.assertEqual(self.source("Glow").name, "Operandi matemission Hot")
        self.assertEqual(self.source("Bulb").name, "Operandi mesh b")
        # another list of objects keeps the bulb's mesh
        self.assertEqual(self.send(self.objects(("1", px), ("2", None))), [])
        self.assertEqual(self.source("Bulb").name, "Operandi mesh b")
        self.assertEqual(self.send(self.inputs(px)), [])
        self.assertEqual(self.source("Arm").type, "NT_TRANSFORM_3D")
        self.assertIsNone(self.source("Mapping"))
        self.assertEqual(self.leftovers(), [])

    def test_keys(self):
        px = {"file": "/lamp.orbx", "variant": 1}
        self.assertEqual(self.send(self.objects(("1", px)), self.inputs(px, {"name": "Paint", "value": [0, 0, 0]})), [])
        with open(os.path.join(self.tmp.name, "OperandiLiveBridge", "a.json"), "w") as f:
            json.dump({"fps": 24, "times": [0, 1], "proxies": [
                {"proxy": px, "input": "Paint", "kind": "value", "values": [[0, 0, 0], [1, 1, 1]]}]}, f)
        self.assertEqual(self.send({"op": "animate", "file": "a.json"}), [])
        self.assertEqual(self.plain(self.source("Paint").anim["values"]), [[0, 0, 0], [1, 1, 1]])

    def test_meshes_saved_as_a_proxy(self):
        lack = {"op": "material", "tag": "Red_Paint", "kind": "universal", "albedo": [1, 0, 0]}
        shape = {"op": "objects", "items": [{"id": i, "key": "k" + i, "file": "k.obj", "subd": 0, "matrix": m}
                                            for i, m in (("1", [[1, 0, 0, 5], [0, 1, 0, 0], [0, 0, 1, 0]]),
                                                         ("2", [[1, 0, 0, 6], [0, 1, 0, 0], [0, 0, 1, 0]]))]}
        self.assertEqual(self.send(lack, shape), [])
        self.lua.execute("""
          for _, x in ipairs(octane.project.getSceneGraph().items) do if x.name:match("^Operandi mesh k") then
            x:connectTo("Paint", octane.project.getSceneGraph():findItemsByName("Operandi mat Red_Paint")[1])
          end end""")
        self.assertEqual(self.send({"op": "proxysave", "gen": 3, "path": "/new.orbx", "items": ["1", "2"]}), [])
        with open(os.path.join(self.out, "proxy_saved.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"gen": 3, "path": "/new.orbx", "inputs": ["Red Paint"]})
        doc = self.info("/new.orbx")
        self.assertEqual([(i["name"], i["kind"], i["default"]) for i in doc["inputs"]],
                         [("Red Paint", "texture", [1, 0, 0])])
        self.assertNotIn("Operandi proxy save", [
            n.name for n in self.lua.eval("octane.project.getSceneGraph().items").values()])

    def test_copies_of_a_proxy_and_what_is_left_over(self):
        px = {"file": "/flat.orbx", "variant": 2}
        scatter = {"op": "scatters", "items": [{"id": "s", "key": "k", "file": "k.obj", "proxy": px, "matrices": []}]}
        red = {"op": "proxyinputs", "items": [{"proxy": px, "inputs": [{"name": "Paint", "value": [1, 0, 0]}]}]}
        self.assertEqual(self.send(self.objects(("1", {"file": "/lamp.orbx"})), scatter, red), [])
        names = self.lua.eval("""function() local o = {}
          for i, x in ipairs(octane.project.getSceneGraph().items) do o[i] = x.name end return o end""")
        # another object list keeps the copy the scatter uses
        self.assertEqual(self.send(self.objects()), [])
        self.assertEqual(sum(n.startswith("Operandi proxy ") for n in names().values()), 1)
        self.assertEqual(sum(n.startswith("Operandi proxydef ") for n in names().values()), 1)
        self.assertEqual(self.send(dict(scatter, items=[]), self.objects(("1", {"file": "/lamp.orbx"})),
                                   self.objects()), [])
        self.assertFalse([n for n in names().values() if "proxy" in n])


if __name__ == "__main__":
    unittest.main()
