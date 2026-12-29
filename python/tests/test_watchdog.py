# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""The live timer's watchdog and the kit's log file."""
import os
import sys
import tempfile
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


class FakeTimer:
    def __init__(self):
        self.stopped = False

    def stop(self):
        self.stopped = True


class WatchdogTest(unittest.TestCase):
    def setUp(self):
        self.timers = []
        fake = types.ModuleType("operandi")
        fake.CommandError = type("CommandError", (Exception,), {})

        def every(seconds, fn, label="Kit", kit=None):
            t = FakeTimer()
            self.timers.append(t)
            return t
        fake.every = every
        self.ran = []
        fake.run = lambda name, **kw: self.ran.append((name, kw))
        self._old = sys.modules.get("operandi")
        sys.modules["operandi"] = fake
        import octane_bridge as kit
        from octane_bridge import Exchange, Live
        self.kit = kit
        self.tmp = tempfile.TemporaryDirectory()
        kit._live = Live(None, Exchange(self.tmp.name))
        kit._timer = FakeTimer()
        kit._restarted = 0.0

    def tearDown(self):
        self.kit._timer = None
        self.kit._live = None
        if self._old is None:
            sys.modules.pop("operandi", None)
        else:
            sys.modules["operandi"] = self._old
        self.tmp.cleanup()

    def log(self):
        path = os.path.join(self.tmp.name, self.kit.LOG_NAME)
        if not os.path.exists(path):
            return ""
        with open(path, encoding="utf-8") as f:
            return f.read()

    def test_a_stalled_timer_is_replaced_once(self):
        kit = self.kit
        old = kit._timer
        kit._last_tick = 1000.0
        self.assertFalse(kit._check_timer(1000.0 + kit.STALL - 1))
        self.assertTrue(kit._check_timer(1000.0 + kit.STALL + 1))
        self.assertTrue(old.stopped)
        self.assertIs(kit._timer, self.timers[0])
        self.assertIn("timer was replaced", self.log())
        # still no tick: not again before RESTART_AGAIN
        self.assertFalse(kit._check_timer(1000.0 + kit.STALL + 2 * kit.STALL))
        self.assertTrue(kit._check_timer(1000.0 + kit.STALL + 1 + kit.RESTART_AGAIN))
        self.assertEqual(len(self.timers), 2)

    def test_no_timer_after_the_link_went_off(self):
        kit = self.kit
        kit.stop()
        kit._last_tick = 0.0
        self.assertFalse(kit._check_timer(1e9))
        self.assertEqual(self.timers, [])

    def test_ticks_in_between_only_follow_the_camera(self):
        kit, calls = self.kit, []
        kit._live.tick = lambda: calls.append("scene")
        kit._live.follow_camera = lambda: calls.append("camera")
        kit._scene_due[0] = 0.0
        kit._tick()
        kit._tick()
        self.assertEqual(calls, ["scene", "camera"])

    def test_a_failing_tick_keeps_the_timer_and_logs(self):
        kit = self.kit

        def broken():
            raise RuntimeError("scene went away")
        kit._live.tick = broken
        kit._live.exchange.service_alive = lambda: True
        for _ in range(2):      # the same error is logged once
            kit._scene_due[0] = 0.0
            kit._tick()
        self.assertEqual(kit._live.note, "Octane: scene went away")
        self.assertEqual(self.log().count("Octane: scene went away"), 1)
        self.assertIn("RuntimeError", self.log())
        self.assertIsNotNone(kit._timer)

    def test_live_without_octane_asks_to_open_it(self):
        kit = self.kit
        kit._live.exchange.service_alive = lambda: False
        kit.askLaunch()
        self.assertEqual(self.ran, [("layout.window", {"hash": "kit.octane_bridge.askLaunch"})])
        kit.askLaunch("no")
        self.assertEqual(self.ran[-1][1], {"hash": "kit.octane_bridge.askLaunch", "open": False})
        kit._live.exchange.service_alive = lambda: True
        self.ran.clear()
        kit.askLaunch()
        self.assertEqual(self.ran, [])

    def test_an_octane_without_the_service_gets_the_script_menu_hint(self):
        from octane_bridge import octane_app
        kit = self.kit
        status = {}
        sys.modules["operandi"].panel_set = lambda panel, key, value: status.__setitem__(key, value)
        kit._live.exchange.service_alive = lambda: False
        old = octane_app.running
        octane_app.running = lambda: True
        grace, kit.QUIT_GRACE = kit.QUIT_GRACE, 0.0
        try:
            kit.launch()
        finally:
            octane_app.running = old
            kit.QUIT_GRACE = grace
        # the question stays open and says what to do, nothing is started
        self.assertEqual(status["status"], kit.ASK_RUNNING)
        self.assertEqual(self.ran, [("layout.window", {"hash": "kit.octane_bridge.askLaunch"})])


if __name__ == "__main__":
    unittest.main()
