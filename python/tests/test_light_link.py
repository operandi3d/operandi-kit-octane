# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Light linking (light_link.py) and the Light Linking panel's command."""
import os
import sys
import tempfile
import tomllib
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

from octane_bridge import Exchange, light_link  # noqa: E402
from octane_bridge.live import merge_transforms  # noqa: E402
from octane_bridge.sync import Sync  # noqa: E402
from test_proxy_service import ProxyServiceTest as Service  # noqa: E402
from test_proxy_service import lua54  # noqa: E402

KIT = os.path.join(os.path.dirname(__file__), "..", "..", "kit.toml")


class LightLinkTest(unittest.TestCase):
    def test_the_mask_has_octanes_bits(self):
        self.assertEqual(light_link.ALL, 4194303)     # Octane's default lightPassMask
        self.assertEqual(light_link.parse({}), light_link.ALL)
        mask = light_link.parse({"sun": "false", "pass1": "off", "pass20": "true"})
        self.assertEqual(mask, light_link.ALL & ~1 & ~(1 << 2))
        self.assertFalse(light_link.switches(mask)["sun"])
        self.assertTrue(light_link.switches(mask)["environment"])
        self.assertEqual(light_link.decode(light_link.encode(mask)), mask)
        self.assertEqual(light_link.encode(light_link.ALL), "")
        self.assertIsNone(light_link.decode(""))
        self.assertEqual(light_link.describe(mask), "not lit by Sunlight, Light Pass 1")
        with self.assertRaises(ValueError):
            light_link.parse({"sun": "maybe"})

    def test_every_field_is_a_panel_field_and_an_argument(self):
        with open(KIT, "rb") as f:
            kit = tomllib.load(f)
        panel = next(p for p in kit["panel"] if p["id"] == "linking")
        self.assertEqual([f["key"] for f in panel["field"]], list(light_link.KEYS))
        args = next(c for c in kit["python"]["command"] if c["name"] == "lightLink")["args"]
        self.assertEqual(args[1:], list(light_link.KEYS))

    def test_the_mask_goes_on_the_objects_layer(self):
        with tempfile.TemporaryDirectory() as tmp:
            sync = Sync(Exchange(tmp))
            sync.link_masks = {"7": 5}
            mesh = {"id": 7, "world": [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]],
                    "points": [[0, 0, 0], [1, 0, 0], [0, 1, 0]], "polygons": [[0, 1, 2]], "revision": 1}
            sent = sync.collect({"meshes": [mesh], "materials": {}})
            objects = next(o for o in sent if o["op"] == "objects")
            self.assertEqual(objects["items"][0]["layer"]["lightPassMask"], 5)
            sync.forget()
            self.assertEqual(sync.link_masks, {"7": 5})


IDENT = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]


def light(lid, mode=None, *items, **more):
    out = dict({"id": lid, "kind": "point", "world": IDENT, "intensity": 1.0}, **more)
    return dict(out, links={"mode": mode, "items": list(items)}) if mode else out


def thing(mid):
    return {"id": mid, "name": "M%d" % mid, "visible": True, "world": IDENT, "revision": "r%d" % mid,
            "points": [[0, 0, 0], [1, 0, 0], [0, 1, mid]], "polygons": [[0, 1, 2]]}


class OwnLinksTest(unittest.TestCase):
    """Operandi's Light Linking on the lights themselves."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.sync = Sync(Exchange(self.tmp.name))

    def send(self, *lights, **more):
        snap = dict({"meshes": [thing(1), thing(2)], "materials": {}, "lights": list(lights)}, **more)
        self.sent = {o["op"]: o for o in self.sync.collect(snap)}
        return self.sent

    def ids(self):
        return {e["id"]: e["emission"].get("lightPassId", 1) for e in self.sent["lights"]["items"]}

    def dark(self):
        """{mesh: the mask's bits that are off}"""
        out = {}
        for o in self.sent["objects"]["items"]:
            mask = (o.get("layer") or {}).get("lightPassMask", light_link.ALL)
            out[o["id"]] = [b for b in range(22) if not mask & (1 << b)]
        return out

    def test_include_and_exclude(self):
        self.send(light(10), light(11, "include", 1), light(12, "exclude", 1), light(13, "include", 1))
        ids = self.ids()
        self.assertEqual(ids["10"], 1)
        self.assertEqual(ids["11"], ids["13"])
        self.assertEqual(len({ids["10"], ids["11"], ids["12"]}), 3)
        self.assertEqual(self.dark(), {"1": [ids["12"] + 1], "2": [ids["11"] + 1]})
        self.assertEqual(self.sync.link_note, "")

    def test_what_a_light_doesnt_light_casts_none_of_its_shadow(self):
        self.send(light(10), light(11, "include", 1, 2), light(12, "exclude", 1), light(13, "exclude", 1, 2))
        sets = {e["id"]: e.get("shadowSet") for e in self.sent["lights"]["items"]}
        both, one = sets["13"], sets["12"]
        self.assertEqual(sets, {"10": None, "11": "-" + both, "12": one, "13": both})
        self.assertEqual({o["id"]: o["layer"]["traceSets"] for o in self.sent["objects"]["items"]},
                         {"1": ",".join(sorted([both, one])), "2": both})
        # a list keeps its set when another goes
        self.send(light(13, "exclude", 1, 2))
        self.assertEqual(self.sent["lights"]["items"][0]["shadowSet"], both)

    def test_a_mesh_lights_links_are_on_its_shape(self):
        glow = light(10, "exclude", 2, kind="mesh", mesh=1, use_mesh_transform=True)
        self.send(glow)
        shape = next(o for o in self.sent["objects"]["items"] if o.get("emitter"))
        self.assertEqual(shape["shadowSet"], "link1")

    def test_an_empty_group(self):
        self.send(light(10, "exclude"), light(11, "include"))
        self.assertEqual(self.ids(), {"10": 1, "11": 20})
        self.assertEqual(self.dark(), {"1": [21], "2": [21]})

    def test_no_links_change_nothing(self):
        self.send(light(10))
        self.assertNotIn("lightPassId", self.sent["lights"]["items"][0]["emission"])
        self.assertNotIn("layer", self.sent["objects"]["items"][0])

    def test_an_id_of_ones_own_stays_where_it_can(self):
        own = {"user_channels": {"octane.lightPassId": 7}}
        self.send(light(10), light(11, "include", 1, **own))
        self.assertEqual((self.ids()["11"], self.dark()["2"], self.sync.link_note), (7, [8], ""))
        self.send(light(10, **own), light(11, "include", 1, **own))
        self.assertEqual(self.ids(), {"10": 7, "11": 20})
        self.assertIn("IDs of their own", self.sync.link_note)

    def test_with_the_panels_switches(self):
        # mesh 1 takes no light of pass 1, mesh 2 only that of pass 1
        self.sync.link_masks = {"1": light_link.ALL & ~(1 << 2), "2": 1 << 2}
        self.send(light(10), light(11, "exclude", 99))
        self.assertEqual(self.ids()["11"], 20)
        self.assertIn(21, self.dark()["1"])
        self.assertNotIn(21, self.dark()["2"])

    def test_the_ids_stay_when_a_light_comes(self):
        self.send(light(12, "include", 2))
        self.send(light(11, "include", 1), light(12, "include", 2))
        self.assertEqual(self.ids(), {"11": 19, "12": 20})

    def test_more_links_than_ids(self):
        self.send(*[light(100 + n, "include", n) for n in range(20)])
        self.assertIn("1 linked light lights everything", self.sync.link_note)

    def test_the_daylights_sun(self):
        self.send(light(10, "exclude", 2, kind="directional"),
                  environment={"kind": "physical", "sun": [0, 1, 0], "sun_light": 10, "intensity": 1.0})
        self.assertEqual(self.sent["lights"]["items"], [])
        self.assertEqual(self.dark(), {"1": [], "2": [0]})
        self.assertEqual(self.sent["environment"]["sunShadowsExclude"], "link1")

    def test_copies_follow_their_mesh(self):
        copies = [{"id": "5:1", "replicator": 5, "source": 1, "count": 1, "revision": "a", "matrices": [IDENT]}]
        self.send(light(10), scatters=copies)
        self.assertNotIn("layer", self.sent["scatters"]["items"][0])
        self.send(light(10, "exclude", 1), scatters=copies)
        self.assertEqual(self.sent["scatters"]["items"][0]["layer"],
                         {"lightPassMask": light_link.ALL & ~(1 << 21), "traceSets": "link1"})

    def test_a_moved_light_keeps_its_links(self):
        full = {"meshes": [thing(1)], "materials": {}, "lights": [light(10, "include", 1)]}
        self.sync.collect(full)
        moved = dict(light(10), world=IDENT[:3] + [[4, 0, 0, 1]])
        sent = self.sync.collect_moves(merge_transforms(full, {"lights": [moved]}))
        item, = next(o for o in sent if o["op"] == "lights")["items"]
        self.assertEqual(item["emission"]["lightPassId"], 20)


@unittest.skipIf(lua54 is None, "needs lupa")
class CopiesLayerTest(Service):
    def test_a_scatter_has_an_object_layer_while_it_needs_one(self):
        def names():
            return set(self.plain(self.lua.eval("""function() local o = {}
              for _, x in ipairs(octane.project.getSceneGraph().items) do o[#o + 1] = x.name end
              return o end""")()))
        def scatter(**more):
            return {"op": "scatters", "items": [dict({"id": "5", "key": "k", "file": "k.obj",
                                                      "matrices": [[[1, 0, 0, 0]]]}, **more)]}
        self.assertEqual(self.send(scatter(layer={"lightPassMask": 5})), [])
        self.assertEqual(self.pin("Operandi ol scatter 5", "lightPassMask"), 5)
        self.assertEqual(self.send(scatter()), [])
        self.assertNotIn("Operandi ol scatter 5", names())
        self.assertEqual(self.send(scatter(layer={"lightPassMask": 5})), [])
        self.assertEqual(self.send({"op": "scatters", "items": []}), [])
        self.assertFalse([n for n in names() if "scatter" in n])

    def test_a_lights_shadow_rule(self):
        def lights(**more):
            return {"op": "lights", "items": [dict({
                "id": "7", "kind": "QUAD", "matrix": [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0]], "size": [1, 1],
                "emission": {"power": 5.0}, "layer": {"camera_visibility": False}}, **more)]}
        for _ in range(2):      # taken away and set again
            self.assertEqual(self.send(lights(shadowSet="-link1")), [])
            self.assertEqual(self.pin("Operandi shadowrule 7", "exclude"), "-link1")
            self.assertEqual(self.pin("Operandi shadowrule 7", "applyToBounceTypes"), 8)
            self.assertEqual(self.send(lights()), [])
            self.assertEqual(self.pin("Operandi shadowrule 7", "exclude"), "no Operandi shadowrule 7")
            self.assertEqual(self.pin("Operandi lightlayer 7", "camera_visibility"), False)


for _name in dir(Service):      # its own tests ran already
    if _name.startswith("test_"):
        setattr(CopiesLayerTest, _name, None)
del Service


class LightLinkCommandTest(unittest.TestCase):
    def setUp(self):
        self.tags, self.panel = {}, {}
        fake = types.ModuleType("operandi")
        fake.CommandError = type("CommandError", (Exception,), {})
        fake.panel_set = lambda panel, key, value: self.panel.__setitem__(key, value)
        fake.items = lambda tag=None, value=None: (
            [{"id": 4, "name": "Key", "selected": False}, {"id": 9, "name": "Cube", "selected": True},
             {"id": 10, "name": "Floor", "selected": True}]
            if tag is None else [{"id": i} for (i, k), v in self.tags.items() if k == tag and v])
        fake.tag = lambda item, kind: self.tags.get((item, kind), "")
        fake.set_tag = lambda item, kind, value: self.tags.__setitem__((item, kind), value)
        fake.run = lambda *a, **k: True
        self._old = sys.modules.get("operandi")
        sys.modules["operandi"] = fake
        import octane_bridge as kit
        from octane_bridge import Live
        self.kit = kit
        self.tmp = tempfile.TemporaryDirectory()
        kit._live = Live(None, Exchange(self.tmp.name))
        kit._live.full = {"meshes": [{"id": 9}, {"id": 10}], "lights": [{"id": 4}]}
        kit._link_panel["ids"] = None

    def tearDown(self):
        self.kit._live = None
        if self._old is None:
            sys.modules.pop("operandi", None)
        else:
            sys.modules["operandi"] = self._old
        self.tmp.cleanup()

    def test_apply_links_every_selected_object(self):
        kit = self.kit
        kit.lightLink("apply", environment="false", pass2="false")
        mask = light_link.ALL & ~(1 << 1) & ~(1 << 3)
        self.assertEqual(kit._live.sync.link_masks, {"9": mask, "10": mask})
        self.assertEqual(self.tags[(9, light_link.TAG)], str(mask))
        self.assertIn("(and 1 more)", self.panel["status"])
        self.assertFalse(self.panel["environment"])
        kit._live.sync.link_masks = {}
        kit._load_link_masks(kit._live)
        self.assertEqual(kit._live.sync.link_masks, {"9": mask, "10": mask})
        kit.lightLink("reset")
        self.assertEqual(kit._live.sync.link_masks, {})
        self.assertEqual(self.tags[(9, light_link.TAG)], "")


if __name__ == "__main__":
    unittest.main()
