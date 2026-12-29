# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
import os
import sys
import tempfile
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

import octane_bridge as kit  # noqa: E402
from octane_bridge import Exchange, Live  # noqa: E402
from test_animation import TimeScene  # noqa: E402


class BlurKeptTest(unittest.TestCase):
    """Motion blur goes with the scene (Leo, 2026-12-15: it was lost with
    every start of the app)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tags = {}
        fake = types.ModuleType("operandi")
        fake.tag = lambda item, key: self.tags.get((item, key), "")
        fake.set_tag = lambda item, key, value: self.tags.__setitem__((item, key), value)
        self._old = sys.modules.get("operandi")
        sys.modules["operandi"] = fake
        self._camera = kit._render_camera
        kit._render_camera = lambda: 7
        self.link = Live(TimeScene(), Exchange(self.tmp.name))

    def tearDown(self):
        kit._render_camera = self._camera
        if self._old is None:
            sys.modules.pop("operandi", None)
        else:
            sys.modules["operandi"] = self._old
        self.tmp.cleanup()

    def test_the_scene_keeps_its_motion_blur(self):
        kit._keep_blur(0.5, "center")
        self.assertEqual(self.tags[(7, kit.BLUR_TAG)], "0.5 center")
        kit._load_blur(self.link)
        self.assertEqual(self.link.blur, (0.5, 2))
        kit._keep_blur(0.0, "center")       # off: nothing comes back
        other = Live(TimeScene(), Exchange(self.tmp.name))
        kit._load_blur(other)
        self.assertIsNone(other.blur)


if __name__ == "__main__":
    unittest.main()
