# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
import json
import os
import sys
import tempfile
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import octane_bridge as kit  # noqa: E402
from octane_bridge import Exchange, Live, compositor, viewtools  # noqa: E402


class FakeTimer:
    def __init__(self):
        self.stopped = False

    def stop(self):
        self.stopped = True


class CompsAtStartTest(unittest.TestCase):
    """The Compositor view shows the open scene's comps from the start
    (Leo, 2026-12-15: a new scene showed the last comp until clicked)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        fake = types.ModuleType("operandi")
        fake.tag = lambda item, key: ""
        fake.set_tag = lambda item, key, value: None
        fake.scene_snapshot = lambda *a, **k: {"camera": {"id": 3}, "time": {"fps": 24.0}}
        self.timers = []
        fake.every = lambda *a, **k: self.timers.append(FakeTimer()) or self.timers[-1]
        self._old = sys.modules.get("operandi")
        sys.modules["operandi"] = fake
        self._saved = (kit._live, kit._comps, kit._comps_kept[0], kit._timer, kit._idle_timer)
        kit._live = Live(kit._Scene(), Exchange(self.tmp.name), follow=False)
        kit._comps, kit._comps_kept[0], kit._timer, kit._idle_timer = None, None, None, None

    def tearDown(self):
        kit._live, kit._comps, kit._comps_kept[0], kit._timer, kit._idle_timer = self._saved
        if self._old is None:
            sys.modules.pop("operandi", None)
        else:
            sys.modules["operandi"] = self._old
        self.tmp.cleanup()

    def test_the_last_sessions_stack_gives_way_at_start(self):
        ui = viewtools.ui_dir(self.tmp.name)
        os.makedirs(ui, exist_ok=True)
        path = os.path.join(ui, "comp_stack.json")
        old = {"tabs": [{"id": "c1", "label": "Img"}], "rows": [{"id": "c1l1"}]}
        with open(path, "w") as f:
            json.dump(old, f)
        kit.start(types.SimpleNamespace(id="octane_bridge"))
        with open(path) as f:
            stack = json.load(f)
        self.assertEqual(stack.get("tabs") or [], [], "a new scene: no comps")
        self.assertEqual(stack.get("rows") or [], [])
        self.assertEqual(len(self.timers), 1)
        kit.start(types.SimpleNamespace(id="octane_bridge"))     # a kit reload
        self.assertTrue(self.timers[0].stopped)
        self.assertEqual(kit._comps, [])
        self.assertIsInstance(compositor.describe([]), list)


if __name__ == "__main__":
    unittest.main()
