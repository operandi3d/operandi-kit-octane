# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Solo Node: the render view shows only the selected texture node."""
import copy
import os
import sys
import tempfile
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import octane_bridge as kit  # noqa: E402
from octane_bridge import Exchange, Live, pages  # noqa: E402


def layer(kind, links=None, **values):
    return {"name": "My " + kind, "kit": "octane_bridge", "kind": "octane_bridge." + kind,
            "values": values, "enabled": True, "links": links or {}}


SCENE = {
    "render": {"width": 1920, "height": 1080}, "meshes": [],
    "camera": {"id": 3, "world": [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 5], [0, 0, 0, 1]], "fov": 40.0},
    "materials": {"Wood": {"kit_layer": 10}, "Other": {"kit_layer": 20}},
    "kit_layers": {"10": layer("universal", {"color": "11"}),
                   "11": layer("mixTexture", {"texture2": "12"}),
                   "12": layer("rgbColor", value=[0.1, 0.2, 0.3]),
                   "13": layer("rgbColor", value=[0.9, 0.0, 0.0]),
                   "20": layer("diffuse")},
}
TREE = {"layers": [{"layer": 1, "parent": None, "type": "Material Group", "tag_type": "Material", "tag": "Wood"}]
        + [{"layer": i, "parent": 1} for i in (10, 11, 12, 13)] + [{"layer": 20, "parent": None}]}


class SoloNodeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.scene = copy.deepcopy(SCENE)
        self.picked = []
        fake = types.ModuleType("operandi")
        fake.CommandError = type("CommandError", (Exception,), {})
        fake.scene_snapshot = lambda *a, **k: copy.deepcopy(self.scene)
        fake.query = lambda q, **k: {
            "operandi.graph.selection": {"level": "material:1", "nodes": self.picked},
            "operandi.shader.selection": {"layers": []}, "operandi.shader.tree": TREE}[q]
        self.error = fake.CommandError
        self._old = sys.modules.get("operandi")
        sys.modules["operandi"] = fake
        self._saved = (kit._live, kit._timer)
        kit._live = Live(kit._Scene(), Exchange(self.tmp.name), follow=False)
        kit._timer = None
        self.sync = kit._live.sync
        self.first = self.sync.collect(self.scene)

    def tearDown(self):
        kit._live, kit._timer = self._saved
        if self._old is None:
            sys.modules.pop("operandi", None)
        else:
            sys.modules["operandi"] = self._old
        self.tmp.cleanup()

    def send(self):
        ops = self.sync.collect(self.scene)
        return ops, {o["tag"]: o for o in ops if o["op"] == "material"}

    def test_the_wired_material_shows_only_the_node(self):
        self.picked = ["layer:12"]
        kit.solo()
        ops, mats = self.send()
        self.assertEqual(list(mats), ["Wood"], "no other material changes")
        tree = mats["Wood"]["tree"]
        self.assertEqual((tree["nt"], list(tree["links"])), ("NT_MAT_DIFFUSE", ["diffuse"]))
        self.assertEqual(tree["links"]["diffuse"]["values"]["value"], [0.1, 0.2, 0.3])
        self.assertEqual(next(o for o in ops if o["op"] == "settings")["kernel"], "info")
        last = [o for o in ops if o.get("node") == "Kernel"][-1]
        self.assertEqual(pages.CHOICES["infoType"][last["pins"]["type"]], "Diffuse Filter")
        self.assertEqual(self.send()[0], [], "sent once")

    def test_off_brings_the_material_and_the_kernel_back(self):
        before = {o["tag"]: o for o in self.first if o["op"] == "material"}
        self.sync.kernel = "directlighting"
        self.send()
        self.picked = ["layer:12"]
        kit.solo()
        self.send()
        kit.solo()      # the same node again
        ops, mats = self.send()
        self.assertEqual(mats, {"Wood": before["Wood"]})
        self.assertEqual(next(o for o in ops if o["op"] == "settings")["kernel"], "directlighting")
        self.assertFalse([o for o in ops if (o.get("pins") or {}).get("type") == 20])

    def test_off_names_the_default_kernel(self):
        self.picked = ["layer:12"]
        kit.solo()
        self.send()
        kit.solo("off")
        ops, _ = self.send()
        self.assertEqual(next(o for o in ops if o["op"] == "settings")["kernel"], "pathtracing")

    def test_another_node_takes_over_and_one_without_a_wire_shows_on_its_group(self):
        self.picked = ["layer:12"]
        kit.solo()
        self.send()
        self.picked = ["layer:13"]
        kit.solo()
        tree = self.send()[1]["Wood"]["tree"]
        self.assertEqual(tree["links"]["diffuse"]["values"]["value"], [0.9, 0.0, 0.0])

    def test_an_edit_of_the_solo_node_goes_over(self):
        self.picked = ["layer:12"]
        kit.solo()
        self.send()
        self.scene["kit_layers"]["12"]["values"]["value"] = [0.5, 0.5, 0.5]
        tree = self.send()[1]["Wood"]["tree"]
        self.assertEqual(tree["links"]["diffuse"]["values"]["value"], [0.5, 0.5, 0.5])

    def test_it_ends_with_the_node(self):
        self.picked = ["layer:12"]
        kit.solo()
        self.send()
        del self.scene["kit_layers"]["12"]
        self.scene["kit_layers"]["11"]["links"] = {}
        ops, mats = self.send()
        self.assertEqual(mats["Wood"]["tree"]["nt"], "NT_MAT_UNIVERSAL")
        self.assertIsNone(self.sync.solo)

    def test_a_restarted_octane_gets_it_again(self):
        self.picked = ["layer:12"]
        kit.solo()
        self.send()
        self.sync.forget()
        self.assertEqual(self.send()[1]["Wood"]["tree"]["label"], "Solo Node")

    def test_a_material_or_nothing_is_refused_and_files_wait(self):
        for picked in ([], ["layer:10"], ["out"]):
            self.picked = picked
            with self.assertRaises(self.error):
                kit.solo()
        self.picked = ["layer:12"]
        kit.solo()
        for call in (lambda: kit.export("/x.orbx"), kit.renderAnimation, kit.addToBatch):
            with self.assertRaisesRegex(self.error, "Solo Node is on"):
                call()


if __name__ == "__main__":
    unittest.main()
