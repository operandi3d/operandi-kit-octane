# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""The Render Passes panel's Show Pass list follows Octane's passes."""
import json
import os
import sys
import tempfile
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

PASSES = [{"id": 0, "name": "Beauty"}, {"id": 21, "name": "Ambient light"},
          {"id": 2003, "name": "Crypto object node name"}]


class PassPanelTest(unittest.TestCase):
    def setUp(self):
        self.panel, self.lists = {}, []
        fake = types.ModuleType("operandi")
        fake.CommandError = type("CommandError", (Exception,), {})
        fake.panel_set = lambda panel, key, value: self.panel.__setitem__(key, value)
        fake.panel_get = lambda panel, key=None: self.panel.get(key)
        self.hidden = []
        fake.panel_hide = lambda panel, keys: self.hidden.append(list(keys))
        fake.panel_choices = lambda panel, key, names: key == "shown" and self.lists.append(list(names))
        self._old = sys.modules.get("operandi")
        sys.modules["operandi"] = fake
        import octane_bridge as kit
        from octane_bridge import Exchange, Live
        self.kit = kit
        self.tmp = tempfile.TemporaryDirectory()
        kit._live = Live(None, Exchange(self.tmp.name))
        kit._shown_pass = "Beauty"
        kit._pass_panel.update(names=None, index=None)
        kit._kernel_panel.update(index=None, hidden_for=None)
        self._every = kit.PANELS_EVERY
        kit.PANELS_EVERY = 0.0
        kit._panels_due[0] = 0.0
        with open(os.path.join(kit._live.exchange.out, "aovs.json"), "w") as f:
            json.dump({"passes": PASSES, "display": 0}, f)

    def tearDown(self):
        self.kit._live = None
        self.kit._shown_pass = "Beauty"
        self.kit.PANELS_EVERY = self._every
        if self._old is None:
            sys.modules.pop("operandi", None)
        else:
            sys.modules["operandi"] = self._old
        self.tmp.cleanup()

    def sent(self):
        ex = self.kit._live.exchange
        out = []
        for name in sorted(os.listdir(ex.inbox)):
            with open(os.path.join(ex.inbox, name)) as f:
                out += json.load(f)["ops"]
        return out

    def test_the_list_follows_octane_and_a_pick_shows_the_pass(self):
        kit = self.kit
        kit._write_view()
        self.assertEqual(self.lists, [["Beauty", "Ambient light", "Crypto object node name"]])
        self.assertEqual(self.panel["shown"], 0)
        kit._write_view()               # nothing new: the list isn't sent again
        self.assertEqual(len(self.lists), 1)
        self.panel["shown"] = 2         # picked in the panel
        kit._write_view()
        self.assertEqual(self.sent(), [{"op": "display", "id": 2003}])
        self.assertEqual(kit._shown_pass, "Crypto object node name")
        # the view's own Pass drop-down moves the panel along
        kit.showPass("Ambient light")
        self.assertEqual(self.panel["shown"], 1)

    def test_without_octane_the_view_offers_only_beauty(self):
        from octane_bridge import viewtools
        self.kit._write_view()          # no heartbeat: Octane's list may be old
        with open(os.path.join(viewtools.ui_dir(self.kit._live.exchange.root), "passes.json")) as f:
            self.assertEqual([i["value"] for i in json.load(f)["items"]], ["Beauty"])
        with open(os.path.join(viewtools.ui_dir(self.kit._live.exchange.root), "view.json")) as f:
            line = json.load(f)["line"]
        self.assertEqual(line["state"], viewtools.NOT_RUNNING, "no old samples or sizes")
        self.assertNotIn("res", line)

    def test_with_the_link_off_octanes_old_list_isnt_offered(self):
        from octane_bridge import viewtools
        ex = self.kit._live.exchange
        open(os.path.join(ex.out, "heartbeat"), "w").close()     # Octane runs
        timer, self.kit._timer = self.kit._timer, None            # the link is off
        try:
            self.kit._write_view()
        finally:
            self.kit._timer = timer
        ui = viewtools.ui_dir(ex.root)
        with open(os.path.join(ui, "passes.json")) as f:
            self.assertEqual([i["value"] for i in json.load(f)["items"]], ["Beauty"])
        with open(os.path.join(ui, "view.json")) as f:
            self.assertEqual(json.load(f)["line"]["state"], viewtools.LINK_OFF)

    def test_the_kernel_choice_switches_octanes_kernel(self):
        kit = self.kit
        kit._write_view()
        self.assertEqual(self.panel["kernelType"], 0)
        self.panel["kernelType"] = 1        # Direct lighting, picked in the panel
        kit._write_view()
        self.assertEqual(kit._live.sync.kernel, "directlighting")
        kit.kernel("pmc")                   # the view's Kernel list
        self.assertEqual(self.panel["kernelType"], 3)

    def test_the_clay_mode_sits_on_the_kernel_page(self):
        kit = self.kit
        kit._kernel_panel.update(clay=None)
        kit._write_view()
        self.assertEqual(self.panel["clayMode"], 0)
        self.panel["clayMode"] = 1          # Clay: grey, picked in the panel
        kit._panels_due[0] = 0.0
        kit._write_view()
        self.assertEqual(kit._clay, "clay")
        kit.clay("normal")
        kit._panels_due[0] = 0.0
        kit._write_view()
        self.assertEqual(self.panel["clayMode"], 0)

    def test_the_idle_picture_starts_the_live_link_on_a_click(self):
        kit = self.kit
        kit._write_view()
        with open(os.path.join(kit._live.exchange.root, "ui", "view.json")) as f:
            self.assertEqual(json.load(f)["click"], "octane_bridge.live on:true")

    def test_the_kernel_page_shows_only_the_chosen_kernels_values(self):
        kit = self.kit
        kit._write_view()
        self.assertIn("photonDepth", self.hidden[-1])
        self.assertNotIn("causticBlur", self.hidden[-1])
        kit._panels_due[0] = 0.0
        kit._write_view()
        self.assertEqual(len(self.hidden), 1, "hidden again only for another kernel")
        self.panel["kernelType"] = 2        # Photon tracing
        kit._write_view()
        kit._panels_due[0] = 0.0
        kit._write_view()
        self.assertNotIn("photonDepth", self.hidden[-1])
        self.assertIn("giMode", self.hidden[-1])


if __name__ == "__main__":
    unittest.main()
