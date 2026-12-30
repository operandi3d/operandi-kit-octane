# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

from octane_bridge import Exchange, Live, octane_app  # noqa: E402
from octane_bridge.render_job import RenderJob, frame_path  # noqa: E402
from test_animation import TimeScene  # noqa: E402


class FramePathTests(unittest.TestCase):
    def test_hashes_take_the_number(self):
        self.assertTrue(frame_path("/r/shot.####.exr", 7).endswith("/r/shot.0007.exr"))

    def test_without_hashes_a_number_goes_before_the_extension(self):
        self.assertTrue(frame_path("/r/shot.png", 12).endswith("/r/shot_0012.png"))


class RenderJobTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ex = Exchange(os.path.join(self.tmp.name, "bridge"))
        open(os.path.join(self.ex.out, "heartbeat"), "w").close()
        self.scene = TimeScene()
        self.live = Live(self.scene, self.ex)

    def tearDown(self):
        self.tmp.cleanup()

    def sent(self):
        ops = []
        for name in sorted(os.listdir(self.ex.inbox)):
            with open(os.path.join(self.ex.inbox, name)) as f:
                ops += json.load(f)["ops"]
        return ops

    def save(self, op, ok=True):
        with open(os.path.join(self.ex.out, "saved.json"), "w") as f:
            json.dump({"id": op["id"], "path": op["path"], "ok": ok}, f)

    def test_frames_go_one_after_the_other(self):
        pattern = os.path.join(self.tmp.name, "out", "f.##.png")
        job = RenderJob(self.live, pattern, start=0.0, end=2 / 24.0, samples=64)
        self.assertTrue(job.tick())
        first = self.sent()
        names = [o["op"] for o in first]
        self.assertEqual(names[:2], ["settings", "camera"])
        self.assertEqual(first[0]["maxSamples"], 64)
        self.assertEqual(first[0]["res"], [640, 480], "full size")
        self.assertIn("animate", names)
        save = [o for o in first if o["op"] == "saveimage"][0]
        self.assertTrue(save["path"].endswith("f.00.png"))
        self.assertEqual(save["when"], "done")
        self.assertTrue(job.tick(), "waits for the frame")
        self.assertEqual(len(self.sent()), len(first))
        self.save(save)
        self.assertTrue(job.tick())
        nxt = self.sent()[len(first):]
        self.assertEqual(nxt[0], {"op": "time", "t": 1 / 24.0})
        self.save(nxt[1])
        job.tick()
        self.save(self.sent()[-1])
        self.assertFalse(job.tick(), "three frames, done")
        self.assertEqual(len(job.saved), 3)
        self.assertEqual(self.sent()[-1], {"op": "animate"}, "the live scene comes back")
        self.assertTrue(job.done and job.error is None)

    def test_an_exr_keeps_the_light_itself(self):
        for ext, linear in (("exr", True), ("png", None)):
            job = RenderJob(self.live, os.path.join(self.tmp.name, "f.##." + ext), start=0.0, end=0.0)
            job.start_ops()
            save = [o for o in job.frame_ops() if o["op"] == "saveimage"][0]
            self.assertEqual(save.get("linear"), linear, ext)

    def test_with_motion_blur_a_frame_beyond_each_end_is_sampled(self):
        self.live.blur = (0.5, 2)
        job = RenderJob(self.live, os.path.join(self.tmp.name, "f.png"), start=0.0, end=2 / 24.0)
        job.tick()
        anim = [o for o in self.sent() if o["op"] == "animate"][0]
        with open(os.path.join(self.ex.root, anim["file"])) as f:
            times = json.load(f)["times"]
        self.assertEqual(len(times), 5)
        self.assertAlmostEqual(times[0], -1 / 24.0)
        self.assertAlmostEqual(times[-1], 3 / 24.0)

    def test_the_compositors_keys_go_with_each_frame(self):
        asked = []

        def per_frame(frames):
            asked.append(frames)
            return {f: [{"op": "comps", "frame": f}] for f in frames}
        job = RenderJob(self.live, os.path.join(self.tmp.name, "f.png"), start=0.0, end=1 / 24.0,
                        per_frame=per_frame)
        job.tick()
        self.assertEqual(asked, [[0, 1]])
        first = self.sent()
        self.assertEqual([o for o in first if o["op"] == "comps"], [{"op": "comps", "frame": 0}])
        self.save([o for o in first if o["op"] == "saveimage"][0])
        job.tick()
        nxt = self.sent()[len(first):]
        self.assertEqual([o["op"] for o in nxt], ["comps", "time", "saveimage"])
        self.assertEqual(nxt[0]["frame"], 1)

    def test_a_failed_save_stops_the_job(self):
        job = RenderJob(self.live, os.path.join(self.tmp.name, "f.png"), start=0.0, end=0.0)
        job.tick()
        save = [o for o in self.sent() if o["op"] == "saveimage"][0]
        self.save(save, ok=False)
        self.assertFalse(job.tick())
        self.assertIn("couldn't save", job.note)


class LaunchTests(unittest.TestCase):
    def test_the_command_line_runs_the_kits_start_script(self):
        script = octane_app.start_script()
        self.assertTrue(script and script.endswith("OperandiLiveBridge_start.lua"))
        # the kit's own service goes along (a --script can't find its folder)
        service = ["-a", os.path.join(os.path.dirname(script), "OperandiLiveBridge_service.lua")]
        self.assertEqual(octane_app.command("/Applications/Octane X.app", script, False),
                         ["open", "-a", "/Applications/Octane X.app", "--args", "--script", script]
                         + service)
        self.assertEqual(octane_app.command("/opt/octane/octane", script, True),
                         ["/opt/octane/octane", "--no-gui", "--script", script, "-a", "headless"]
                         + service)

    def test_a_missing_program_is_said(self):
        tmp = tempfile.TemporaryDirectory()
        try:
            ex = Exchange(tmp.name)
            msg = octane_app.launch(ex, configured=os.path.join(tmp.name, "nothing"))
            self.assertTrue("not found" in msg or "runs without" in msg, msg)
        finally:
            tmp.cleanup()

    def test_the_first_start_shows_octanes_window_for_the_sign_in(self):
        tmp = tempfile.TemporaryDirectory()
        old_popen, old_find, old_running = (octane_app.subprocess.Popen, octane_app.find_app,
                                            octane_app.running)
        started = []
        try:
            ex = Exchange(tmp.name)
            octane_app.subprocess.Popen = lambda cmd, **kw: started.append(cmd)
            octane_app.find_app = lambda configured="": "/opt/octane/octane"
            octane_app.running = lambda: False
            msg = octane_app.launch(ex, headless=True)
            self.assertNotIn("--no-gui", started[-1])
            self.assertIn("sign in", msg)
            octane_app.mark_connected(ex)
            octane_app.launch(ex, headless=True)
            self.assertIn("--no-gui", started[-1])
            # the heartbeat of an Octane that was just quit: started again
            open(os.path.join(ex.out, "heartbeat"), "w").close()
            octane_app.launch(ex, headless=True)
            self.assertEqual(len(started), 3)
            octane_app.running = lambda: True
            grace, octane_app.QUIT_GRACE = octane_app.QUIT_GRACE, 0.0
            try:
                self.assertEqual(octane_app.launch(ex, headless=True), "Octane is connected already")
            finally:
                octane_app.QUIT_GRACE = grace
            # a running Octane beats again: no need to wait out the grace
            octane_app.running = lambda: True
            beats = iter(range(100))
            old_beat = octane_app._heartbeat
            octane_app._heartbeat = lambda exchange: next(beats)
            try:
                self.assertEqual(octane_app.launch(ex, headless=True), "Octane is connected already")
            finally:
                octane_app._heartbeat = old_beat
            # still listed for a moment after the quit, then gone: started
            closing = iter([True, True, False, False])
            octane_app.running = lambda: next(closing, False)
            octane_app.launch(ex, headless=True)
            self.assertEqual(len(started), 4)
        finally:
            octane_app.subprocess.Popen, octane_app.find_app, octane_app.running = (
                old_popen, old_find, old_running)
            tmp.cleanup()

    def test_an_octane_that_never_answers_is_said_with_its_last_words(self):
        tmp = tempfile.TemporaryDirectory()
        try:
            ex = Exchange(tmp.name)
            with open(os.path.join(tmp.name, "octane.log"), "w") as f:
                f.write("an older run\n")
            since = octane_app.log_size(ex)
            with open(os.path.join(tmp.name, "octane.log"), "a") as f:
                f.write("Licence not activated\n\n")
            now = [0.0]

            def sleep(s):
                now[0] += s
            why = octane_app.wait_for_service(ex, since, wait=3, clock=lambda: now[0], sleep=sleep)
            self.assertIn("signed in", why)
            self.assertIn("Licence not activated", why)
            self.assertNotIn("older run", why)
            self.assertFalse(octane_app.connected_before(ex))
            ex.service_alive = lambda: True
            self.assertIsNone(octane_app.wait_for_service(ex, since, wait=3, clock=lambda: now[0],
                                                          sleep=sleep))
            self.assertTrue(octane_app.connected_before(ex))
        finally:
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
