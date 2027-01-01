# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Octane's settings pages as the settings of its renderer on the Render item."""
import json
import os
import sys
import tempfile
import tomllib
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from octane_bridge import Exchange, Live, pages, renderer_settings  # noqa: E402

KIT = os.path.join(os.path.dirname(__file__), "..", "..", "kit.toml")


def manifest():
    with open(KIT, "rb") as f:
        return tomllib.load(f)


def declared():
    return manifest()["renderer"][0]["setting"]


class ManifestTest(unittest.TestCase):
    def setUp(self):
        self.kit = manifest()
        self.rows = {s["key"]: s for s in declared()}

    def test_the_tables_are_made_from_the_panels(self):
        with open(KIT) as f:
            text = f.read()
        kept = text.split(renderer_settings.BEGIN + "\n")[1].split("\n" + renderer_settings.END)[0]
        self.assertEqual(kept, renderer_settings.manifest_tables({p["id"]: p for p in self.kit["panel"]}),
                         "run python3 -m octane_bridge.renderer_settings in python/")

    def test_the_renderer_runs_a_command_that_takes_the_job(self):
        [renderer] = self.kit["renderer"]
        self.assertEqual("%s.%s" % (self.kit["kit"]["id"], renderer["name"]), renderer_settings.RENDERER)
        command = next(c for c in self.kit["python"]["command"] if c["name"] == renderer["command"])
        self.assertEqual(command["args"], ["job"])

    def test_every_setting_has_a_row_with_the_pages_default(self):
        wanted = [k for page in pages.PAGES for k in pages.keys(page)] + list(renderer_settings.VIEW_KEYS)
        own = [renderer_settings.APPLY_IMAGER] + list(renderer_settings.COLOR)
        self.assertEqual(sorted(self.rows), sorted(wanted + own))
        self.assertEqual(renderer_settings.to_color({k: s["default"] for k, s in self.rows.items()}),
                         renderer_settings.COLOR)
        defaults = {k: s["default"] for k, s in self.rows.items() if k not in own}
        self.assertEqual(defaults, renderer_settings.from_settings({}))
        self.assertEqual(renderer_settings.to_pages(defaults), {})

    def test_operandi_keeps_every_hint(self):
        # it leaves out a range or a list the default doesn't fit
        for s in self.rows.values():
            if "choices" in s:
                self.assertIn(s["default"], [c["value"] for c in s["choices"]], s["key"])
            self.assertLessEqual(s.get("min", s["default"]), s["default"], s["key"])
            self.assertGreaterEqual(s.get("max", s["default"]), s["default"], s["key"])

    def test_values_of_other_kernels_grey_out(self):
        self.assertEqual(self.rows["maxRejects"]["enabled_by"], {"key": "kernelType", "is": [3]})
        self.assertNotIn("enabled_by", self.rows["maxSamples"])
        self.assertNotIn("enabled_by", self.rows["exposure"])


class ValuesTest(unittest.TestCase):
    def test_there_and_back(self):
        kept = {"kernel": {"diffuseDepth": 3, "giMode": 2}, "imager": {"exposure": 2.5},
                "view": {"kernel": "pmc", "clay": "color", "scale": -1280.0}}
        values = renderer_settings.from_settings(kept)
        back = renderer_settings.to_pages(values)
        self.assertEqual(pages.changed_nodes(back), pages.changed_nodes(kept))
        self.assertEqual((back["kernel"]["diffuseDepth"], back["kernel"]["giMode"]), (3, 2))
        self.assertNotIn("maxRejects", back["kernel"])      # Octane keeps its own
        self.assertEqual(renderer_settings.to_view(values), kept["view"])

    def test_a_sparse_value_put_back_is_still_sent(self):
        values = renderer_settings.from_settings({})
        self.assertEqual(renderer_settings.to_pages(values, {"kernel": {"giMode": 2}})["kernel"]["giMode"], 1)

    def test_changed_rows_come_before_an_older_kits_values(self):
        old = renderer_settings.from_settings({"imager": {"exposure": 2.0, "gamma": 2.0}})
        now = renderer_settings.from_settings({"imager": {"gamma": 3.0}})
        both = renderer_settings.merged(now, old)
        self.assertEqual((both["exposure"], both["gamma"]), (2.0, 3.0))


class FakeOperandi:
    """One scene: a render camera's tags, the Render item's settings and
    perhaps the settings item of a test version."""

    def __init__(self):
        self.rows = {s["key"]: s for s in declared()}
        self.values = {k: s["default"] for k, s in self.rows.items()}
        self.tags, self.panel, self.items_, self.commands = {}, {}, {}, []
        self.renderer = "cycles"
        self.locked = False
        m = self.module = types.ModuleType("operandi")
        m.CommandError = type("CommandError", (Exception,), {})
        m.run, m.query = self.run, self.query
        m.tag = lambda item, kind: self.tags.get((item, kind), "")
        m.set_tag = lambda item, kind, value: self.tags.__setitem__((item, kind), value)
        m.items = lambda tag=None: [dict(d, id=i) for i, d in self.items_.items()
                                    if tag is None or tag in d.get("tags", ())]
        m.scene_snapshot = lambda *_, **__: self.snapshot()
        m.panel_set = lambda panel, key, value: self.panel.__setitem__((panel, key), value)

    def snapshot(self, **_):
        return {"camera": {"id": 1}, "meshes": [],
                "kit_items": [dict(d, id=i) for i, d in self.items_.items() if "kind" in d]}

    def query(self, command, **a):
        if command != renderer_settings.SETTING or a != {"renderer": renderer_settings.RENDERER}:
            raise self.module.CommandError("no such query")
        return [dict(s, value=self.values[k]) for k, s in self.rows.items()]

    def run(self, command, **a):
        self.commands.append(command)
        if command == renderer_settings.SETTING:
            if self.locked:
                raise self.module.CommandError("refused")
            kind = self.rows[a["key"]]["type"]
            self.values[a["key"]] = {"bool": lambda t: t == "true", "float": float, "int": int,
                                     "string": str}[kind](a["value"])
        elif command == "operandi.render.renderer":
            self.renderer = a["name"]
        elif command == "item.delete":
            del self.items_[a["item"]]


class SceneTest(unittest.TestCase):
    def setUp(self):
        import octane_bridge as kit
        self.kit = kit
        self.op = FakeOperandi()
        self.old = sys.modules.get("operandi")
        sys.modules["operandi"] = self.op.module
        self.tmp = tempfile.TemporaryDirectory()
        self.link = Live(self.op, Exchange(self.tmp.name))
        self.saved = {n: getattr(kit, n) for n in ("_live", "_settings", "_timer", "_clay", "_write_view")}
        kit._live, kit._settings, kit._timer, kit._clay = self.link, None, None, "normal"
        kit._write_view = lambda *a, **k: None
        kit._seen_settings[0] = kit._items_seen[0] = None

    def tearDown(self):
        for n, v in self.saved.items():
            setattr(self.kit, n, v)
        self.kit._seen_settings[0] = self.kit._items_seen[0] = None
        self.tmp.cleanup()
        if self.old is None:
            sys.modules.pop("operandi", None)
        else:
            sys.modules["operandi"] = self.old

    def follow(self):
        """What a live tick does once it read the scene."""
        self.link.kit_items = self.op.snapshot()["kit_items"]
        self.kit._follow_settings(self.link)

    def test_another_kernel_type_takes_the_kernels_values_along(self):
        self.op.values.update(diffuseDepth=3)
        self.follow()
        sent = []
        self.link.exchange.send = sent.extend
        self.op.values.update(kernelType=1)
        self.follow()
        self.assertFalse([o for o in sent if o.get("node") == "Kernel"], "not to the old kernel's node")
        out = self.link.sync.collect({"render": {}, "materials": {}, "meshes": []})
        names = [(o["op"], o.get("node")) for o in out]
        kernel = [o for o in out if o.get("node") == "Kernel"]
        self.assertEqual(kernel[-1]["pins"]["maxDiffuseDepth|diffusedepth"], 3)
        self.assertLess(names.index(("settings", None)), names.index(("nodepins", "Kernel")))

    def test_a_row_changes_octane_and_the_panel(self):
        self.follow()
        self.op.values.update(diffuseDepth=3, kernelType=1, clayMode=1, passZDepth=True, previewSize=1)
        self.follow()
        self.assertEqual(self.link.sync.node_values["kernel"]["diffuseDepth"], 3)
        self.assertEqual((self.link.sync.kernel, self.link.sync.scale), ("directlighting", -1280.0))
        self.assertEqual(self.kit._clay, "clay")
        self.assertEqual(self.op.panel[("octane_bridge.kernel", "diffuseDepth")], 3)
        self.assertEqual(pages.chosen_passes(self.link.sync.node_values), {"renderPassZDepth": True})
        self.op.panel.clear()
        self.op.values["exposure"] = 2.0
        self.follow()           # a drag: only what changed goes to the panel
        self.assertEqual(sorted(k for _, k in self.op.panel), ["exposure", "status"])
        self.op.values["diffuseDepth"] = 8      # an undo
        self.follow()
        self.assertEqual(self.op.panel[("octane_bridge.kernel", "diffuseDepth")], 8)

    def test_the_panel_and_the_view_change_the_rows(self):
        self.op.values["exposure"] = 4.0        # a row, before any tick
        self.kit.settings("kernel", "apply", maxSamples="100")
        self.kit.kernel("photontracing")
        self.kit.clay("color")
        self.kit.scale("-1920")
        self.assertEqual([self.op.values[k] for k in
                          ("maxSamples", "kernelType", "clayMode", "exposure", "previewSize")],
                         [100, 2, 2, 4.0, 2])
        self.kit.settings("kernel", "reset")
        self.assertEqual((self.op.values["maxSamples"], self.op.values["kernelType"]), (2048, 2))
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "settings.json")))

    def color_ops(self):
        self.follow()
        return self.kit._color_ops(self.link)

    def test_ocio_and_the_lut_go_with_the_scene(self):
        lut = os.path.join(self.tmp.name, "warm.cube")
        open(lut, "w").close()
        self.assertEqual(self.color_ops(), [])      # none set: Octane's own stay
        self.op.values.update(ocioView="sRGB: Filmic", lutFile=lut, lutStrength=0.5)
        view, lut_op = self.color_ops()
        self.assertEqual((view["op"], view["view"], "config" in view), ("ocio", "sRGB: Filmic", False))
        self.assertEqual((lut_op["file"], lut_op["strength"]), (lut, 0.5))
        self.assertEqual(self.color_ops(), [])
        self.link.sync.forget()                     # another Octane has none of it
        self.assertEqual(len(self.kit._color_ops(self.link)), 2)
        self.op.values.update(ocioView="", lutFile="", lutStrength=1.0)     # an undo
        self.assertEqual([o.get("view", o.get("file")) for o in self.color_ops()], ["", ""])

    def test_the_colour_command_changes_the_rows(self):
        self.kit.color(view="sRGB: Filmic", look="(none)", lut="", config="")
        self.assertEqual((self.op.values["ocioView"], self.op.values["ocioLook"]), ("sRGB: Filmic", ""))
        self.assertEqual(self.color_ops(), [])      # it went already

    def test_operandi_tells_what_changed(self):
        heard = {}
        given = {}
        self.op.module.on = lambda kind, fn, kit=None: heard.__setitem__(kind, fn)
        self.op.module.renderer_choices = lambda key, choices, renderer: given.__setitem__(key, choices)
        config = os.path.join(self.tmp.name, "config.ocio")
        with open(config, "w") as f:
            f.write("displays:\n  sRGB:\n    - !<View> {name: Filmic, colorspace: x}\n")
        ask = self.op.module.query
        self.op.module.query = lambda command, key=None, **a: self.op.values[key] if key else ask(command, **a)
        try:
            self.kit._hear_settings()
            self.assertEqual(given["ocioView"], [{"value": "", "label": "(none)"}])
            self.follow()
            self.op.values.update(exposure=2.0, ocioConfig=config)
            self.follow()
            self.assertEqual(self.link.sync.node_values.get("imager", {}).get("exposure", 1.0), 1.0)
            tell = heard["render_settings_changed"]
            tell({"settings": {"other.kit": ["exposure"]}})
            self.assertFalse(self.kit._heard[0])
            tell({"settings": {renderer_settings.RENDERER: ["exposure", "ocioConfig"]}})
            self.follow()
            self.assertEqual(self.link.sync.node_values["imager"]["exposure"], 2.0)
            self.assertEqual([c["value"] for c in given["ocioView"]], ["", "sRGB: Filmic"])
        finally:
            self.kit._heard[0] = None

    def test_files_never_get_a_views_camera(self):
        self.kit._view = types.SimpleNamespace(over=False)
        try:
            with self.assertRaises(self.op.module.CommandError):
                self.kit.export("/tmp/a.orbx")
            self.kit._view.over = True
            self.kit._view_refuses("export")
        finally:
            self.kit._view = None

    def test_a_refused_value_keeps_the_row(self):
        self.op.locked = True
        self.kit.settings("imager", "apply", exposure="2.0")
        self.assertEqual(self.op.values["exposure"], 1.0)

    def test_an_older_scenes_settings_move_to_the_render_item(self):
        self.op.tags[(1, pages.TAG)] = json.dumps({"imager": {"exposure": 2.0}, "view": {"kernel": "pmc"}})
        self.follow()       # they count, but a tick changes nothing in the scene
        self.assertEqual(self.link.sync.node_values["imager"]["exposure"], 2.0)
        self.assertEqual((self.op.commands, self.op.values["exposure"]), ([], 1.0))
        self.kit.useRenderer()
        self.assertEqual(self.op.renderer, "octane_bridge.octane")
        self.assertEqual((self.op.values["exposure"], self.op.values["kernelType"]), (2.0, 3))
        self.assertEqual(self.op.tags[(1, pages.TAG)], "")
        self.op.values["exposure"] = 1.0    # back to the default: nothing old returns
        self.follow()
        self.assertEqual(self.link.sync.node_values.get("imager", {}).get("exposure", 1.0), 1.0)

    def test_a_test_versions_settings_item_moves_and_goes(self):
        self.op.items_ = {
            9: {"kind": renderer_settings.OLD_ITEM, "values": {"exposure": 3.0, "giMode": 2}},
            20: {"parent": 9, "tags": [renderer_settings.OLD_DISC_TAG]},
            21: {"parent": 9},
        }
        self.kit._move_old_settings(self.link)
        self.assertEqual((self.op.values["exposure"], self.op.values["giMode"]), (3.0, 2))
        self.assertEqual(list(self.op.items_), [21])
        self.op.commands.clear()
        self.kit._move_old_settings(self.link)      # once
        self.assertEqual(self.op.commands, [])


if __name__ == "__main__":
    unittest.main()
