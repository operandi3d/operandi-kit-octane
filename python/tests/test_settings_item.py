# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""The Octane Settings item: the settings pages in Operandi's Properties."""
import os
import sys
import tempfile
import tomllib
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from octane_bridge import Exchange, Live, pages, settings_item  # noqa: E402

KIT = os.path.join(os.path.dirname(__file__), "..", "..", "kit.toml")


def manifest():
    with open(KIT, "rb") as f:
        return tomllib.load(f)


class ManifestTest(unittest.TestCase):
    def setUp(self):
        self.kit = manifest()
        self.item = next(i for i in self.kit["item"] if i["name"] == "settings")
        self.sections = [p for p in self.kit["properties"]
                         if p["target"] == "item:" + settings_item.KIND]

    def test_the_tables_are_made_from_the_panels(self):
        with open(KIT) as f:
            text = f.read()
        kept = text.split(settings_item.BEGIN + "\n")[1].split("\n" + settings_item.END)[0]
        panels = {p["id"]: p for p in self.kit["panel"]}
        self.assertEqual(kept, settings_item.manifest_tables(panels),
                         "run python3 -m octane_bridge.settings_item in python/")

    def test_every_setting_has_one_value_and_one_row(self):
        wanted = [k for page in pages.PAGES for k in pages.keys(page)] + list(settings_item.VIEW_KEYS)
        fields = {f["key"]: f for f in self.item["field"]}
        rows = [f for s in self.sections for f in s["field"]]
        self.assertEqual(sorted(fields), sorted(wanted))
        self.assertEqual(sorted(r["channel"] for r in rows), sorted(wanted))
        for r in rows:
            f = fields[r["channel"]]
            for part in ("kind", "default", "min", "max", "choices"):
                self.assertEqual(r.get(part), f.get(part), r["channel"])

    def test_a_label_names_one_row(self):
        # Operandi tells a kit's rows apart by their labels
        labels = [f["label"] for f in self.item["field"]]
        self.assertEqual(len(labels), len(set(labels)))
        for s in self.sections:
            labels = [f["label"] for f in s["field"]]
            self.assertEqual(len(labels), len(set(labels)), s["label"])

    def test_the_defaults_are_the_pages(self):
        fields = {f["key"]: f["default"] for f in self.item["field"]}
        self.assertEqual(fields, settings_item.from_settings({}))
        self.assertEqual(settings_item.to_pages(fields), {})


class ValuesTest(unittest.TestCase):
    def test_there_and_back(self):
        kept = {"kernel": {"diffuseDepth": 3, "giMode": 2}, "imager": {"exposure": 2.5},
                "view": {"kernel": "pmc", "clay": "color"}}
        values = settings_item.from_settings(kept)
        back = settings_item.to_pages(values)
        self.assertEqual(pages.changed_nodes(back), pages.changed_nodes(kept))
        self.assertEqual((back["kernel"]["diffuseDepth"], back["kernel"]["giMode"]), (3, 2))
        self.assertNotIn("maxRejects", back["kernel"])      # Octane keeps its own
        self.assertEqual(settings_item.to_view(values), {"kernel": "pmc", "clay": "color"})

    def test_a_sparse_value_put_back_is_still_sent(self):
        values = settings_item.from_settings({})
        self.assertEqual(settings_item.to_pages(values, {"kernel": {"giMode": 2}})["kernel"]["giMode"], 1)

    def test_only_changes_are_written(self):
        now = settings_item.from_settings({})
        wanted = settings_item.from_settings({"imager": {"exposure": 2.0, "aces": True}, "kernel": {"lightIds": "s 1"}})
        self.assertEqual(sorted(settings_item.changes(now, wanted)),
                         [("aces", "true"), ("exposure", "2.0"), ("lightIds", "s 1")])


class FakeOperandi:
    """The one scene: a render camera's tag and the settings item."""

    def __init__(self):
        self.tags, self.values, self.selected, self.panel = {}, None, None, {}
        self.locked = False
        self.discs = {}
        self.fields = {f["key"]: f for i in manifest()["item"] if i["name"] == "settings" for f in i["field"]}
        m = self.module = types.ModuleType("operandi")
        m.CommandError = type("CommandError", (Exception,), {})
        m.run = self.run
        m.tag = lambda item, kind: self.tags.get((item, kind), "")
        m.set_tag = lambda item, kind, value: self.tags.__setitem__((item, kind), value)
        m.items = self.items
        m.scene_snapshot = lambda **_: self.snapshot()
        m.panel_set = lambda panel, key, value: self.panel.__setitem__((panel, key), value)

    def snapshot(self, **_):
        items = [] if self.values is None else [
            {"id": 9, "kind": settings_item.KIND, "values": dict(self.values)}]
        return {"camera": {"id": 1}, "kit_items": items, "meshes": []}

    def items(self, tag=None):
        out = [{"id": 9}] if self.values is not None else []
        out += [{"id": i, "parent": d["parent"]} for i, d in self.discs.items()]
        return [i for i in out if tag is None or (i["id"], tag) in self.tags]

    def run(self, command, **a):
        if command == "item.create" and a["type"] == "locator":
            self.discs[20 + len(self.discs)] = {"parent": a["parent"]}
        elif command == "item.channel" and a["item"] in self.discs:
            self.discs[a["item"]][a["name"]] = a["value"]
        elif command == "item.create":
            self.values = {k: f["default"] for k, f in self.fields.items()}
        elif command == "select.item":
            self.selected = a["item"]
        elif command == "item.channel":
            if self.locked:
                raise self.module.CommandError("locked")
            kind = self.fields[a["name"]]["kind"]
            self.values[a["name"]] = {"check": lambda t: t == "true", "number": float,
                                      "text": str}.get(kind, int)(a["value"])


class ItemTest(unittest.TestCase):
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
        kit._item_seen[0] = kit._items_seen[0] = None

    def tearDown(self):
        for n, v in self.saved.items():
            setattr(self.kit, n, v)
        self.kit._item_seen[0] = self.kit._items_seen[0] = None
        self.tmp.cleanup()
        if self.old is None:
            sys.modules.pop("operandi", None)
        else:
            sys.modules["operandi"] = self.old

    def follow(self):
        """What a live tick does once it read the scene."""
        self.link.kit_items = self.op.snapshot()["kit_items"]
        self.kit._follow_settings_item(self.link)

    def test_the_new_item_takes_the_scenes_values(self):
        self.kit.settings("imager", "apply", exposure="2.5")
        self.kit.kernel("pmc")
        self.kit.settingsItem()
        self.assertEqual((self.op.values["exposure"], self.op.values["kernelType"]), (2.5, 3))
        self.assertEqual(self.op.selected, 9)
        self.op.values["exposure"] = 3.0
        self.kit.settingsItem()             # there is one: only selected
        self.assertEqual(self.op.values["exposure"], 3.0)

    def test_a_disc_in_the_3d_view_selects_the_settings(self):
        self.kit.settingsItem()
        self.kit.settingsItem()
        [disc] = self.op.discs.values()         # one, however often it runs
        self.assertEqual((disc["parent"], disc["redirect"], disc["isShape"]), (9, "9", "Circle"))
        self.assertEqual(self.op.selected, 9)
        self.op.discs.clear()                   # deleted: made again
        self.kit.settingsItem()
        self.assertEqual(len(self.op.discs), 1)

    def test_a_row_changes_octane_and_the_panel(self):
        self.kit.settingsItem()
        self.follow()
        self.op.values.update(diffuseDepth=3, kernelType=1, clayMode=1, passZDepth=True)
        self.follow()
        self.assertEqual(self.link.sync.node_values["kernel"]["diffuseDepth"], 3)
        self.assertEqual(self.link.sync.kernel, "directlighting")
        self.assertEqual(self.kit._clay, "clay")
        self.assertEqual(self.op.panel[("octane_bridge.kernel", "diffuseDepth")], 3)
        self.assertEqual(pages.chosen_passes(self.link.sync.node_values), {"renderPassZDepth": True})
        self.op.panel.clear()
        self.op.values["exposure"] = 2.0
        self.follow()           # a drag: only what changed goes to the panel
        self.assertEqual(sorted(k for _, k in self.op.panel), ["exposure", "status"])
        # an undo gives the item its old value back
        self.op.values["diffuseDepth"] = 8
        self.follow()
        self.assertEqual(self.op.panel[("octane_bridge.kernel", "diffuseDepth")], 8)

    def test_the_panel_and_the_view_change_the_item(self):
        self.kit.settingsItem()
        self.op.values["exposure"] = 4.0        # a row, before any tick
        self.kit.settings("kernel", "apply", maxSamples="100")
        self.kit.kernel("photontracing")
        self.kit.clay("color")
        self.assertEqual([self.op.values[k] for k in ("maxSamples", "kernelType", "clayMode", "exposure")],
                         [100, 2, 2, 4.0])
        self.kit.settings("kernel", "reset")
        self.assertEqual(self.op.values["maxSamples"], 2048)
        self.assertEqual(self.op.values["kernelType"], 2)

    def test_an_old_snapshot_doesnt_take_a_command_back(self):
        self.kit.settingsItem()
        self.follow()
        self.kit.settings("imager", "apply", exposure="2.0")
        self.kit._follow_settings_item(self.link)       # the same snapshot as before
        self.assertEqual(self.link.sync.node_values["imager"]["exposure"], 2.0)

    def test_without_the_item_the_cameras_tag_counts_again(self):
        self.kit.settings("imager", "apply", exposure="2.0")
        self.kit.settingsItem()
        self.follow()
        self.op.values["exposure"] = 5.0
        self.follow()
        self.op.values = None                           # deleted
        self.follow()
        self.assertEqual(self.link.sync.node_values["imager"]["exposure"], 2.0)

    def test_a_locked_item_keeps_its_values(self):
        self.kit.settingsItem()
        self.op.locked = True
        self.kit.settings("imager", "apply", exposure="2.0")
        self.assertEqual(self.op.values["exposure"], 1.0)

    def test_a_tick_keeps_the_list_of_kit_items(self):
        self.op.values = {"exposure": 2.0}
        self.link.full_snapshot()
        self.assertEqual(settings_item.find(self.link.kit_items)["id"], 9)


if __name__ == "__main__":
    unittest.main()
