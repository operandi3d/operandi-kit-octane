# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""OCIO configs: their views and looks for the panel, the config sent."""
import json
import os
import sys
import tempfile
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from octane_bridge import Exchange, ocio  # noqa: E402

CONFIG = """ocio_profile_version: 2
roles:
  default: Raw
displays:
  sRGB:
    - !<View> {name: ACES 1.0 - SDR Video, colorspace: Output - sRGB}
    - !<View> {name: Raw, colorspace: Raw}
  "Rec.1886 Rec.709 - Display":
    - !<View> {name: "ACES 1.0 - SDR Video", colorspace: x}
active_displays: [sRGB]
active_views: []
looks:
  - !<Look>
    name: Kodak 2383
    process_space: ACEScct
  - !<Look> {name: Bleach, process_space: x}
"""


class OcioTest(unittest.TestCase):
    def test_views_and_looks_of_a_config(self):
        info = ocio.parse(CONFIG)
        self.assertEqual(info["views"], ["sRGB: ACES 1.0 - SDR Video", "sRGB: Raw"])
        self.assertEqual(info["looks"], ["Kodak 2383", "Bleach"])
        self.assertEqual(ocio.view_choices(info)[0], ocio.NONE)
        self.assertEqual(ocio.look_choices(info)[:2], [ocio.NONE, ocio.VIEW_LOOK])

    def test_every_display_without_active_displays(self):
        info = ocio.parse(CONFIG.replace("active_displays: [sRGB]\n", ""))
        self.assertIn("Rec.1886 Rec.709 - Display: ACES 1.0 - SDR Video", info["views"])

    def test_an_unreadable_config_has_no_names(self):
        self.assertEqual(ocio.read("/no/such.ocio"), {"views": [], "looks": []})


class OcioPanelTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.config = os.path.join(self.tmp.name, "studio.ocio")
        with open(self.config, "w") as f:
            f.write(CONFIG)
        self.panel = {"ocioConfig": self.config, "ocioView": 0, "ocioLook": 0, "lut": ""}
        self.lists = {}
        fake = types.ModuleType("operandi")
        fake.CommandError = type("CommandError", (Exception,), {})
        fake.panel_get = lambda panel, key=None: self.panel.get(key)
        fake.panel_set = lambda panel, key, value: self.panel.__setitem__(key, value)
        fake.panel_choices = lambda panel, key, names: self.lists.__setitem__(key, list(names))
        self._old = sys.modules.get("operandi")
        sys.modules["operandi"] = fake
        import octane_bridge as kit
        from octane_bridge import Live
        self.kit = kit
        kit._ocio["config"] = None
        kit._live = Live(None, Exchange(os.path.join(self.tmp.name, "bridge")))

    def tearDown(self):
        self.kit._live = None
        if self._old is None:
            sys.modules.pop("operandi", None)
        else:
            sys.modules["operandi"] = self._old
        self.tmp.cleanup()

    def test_the_panel_lists_the_config_and_sends_the_picked_view(self):
        kit = self.kit
        kit._sync_ocio_panel()
        self.assertEqual(self.lists["ocioView"], ["(none)", "sRGB: ACES 1.0 - SDR Video", "sRGB: Raw"])
        self.assertEqual(self.lists["ocioLook"], ["(none)", "(view look)", "Kodak 2383", "Bleach"])
        self.panel.update(ocioView=1, ocioLook=2)
        kit.color()
        ex = kit._live.exchange
        name = sorted(os.listdir(ex.inbox))[-1]
        with open(os.path.join(ex.inbox, name)) as f:
            sent = json.load(f)["ops"]
        self.assertEqual(sent[0], {"op": "ocio", "view": "sRGB: ACES 1.0 - SDR Video",
                                   "look": "Kodak 2383", "config": self.config,
                                   "use_config": True})


if __name__ == "__main__":
    unittest.main()
