# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Operandi's Render through Octane: one frame, a range, and how it ends."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

from octane_bridge import Exchange, Live, render_frame  # noqa: E402
from test_animation import TimeScene  # noqa: E402


class Job:
    """operandi.RenderJob as far as the kit uses it."""

    def __init__(self, folder, frame=1, size=(320, 240)):
        self.id, self.frame, self.time = str(frame), frame, frame / 24.0
        self.width, self.height = size
        self.output_folder = os.path.join(folder, "job%d" % frame)
        os.makedirs(self.output_folder)
        self.settings, self.cancelled = {"applyImager": True}, False
        self.scene = TimeScene()
        self.said, self.ended = [], None
        for name in ("progress", "status", "note", "partial"):
            setattr(self, name, lambda value, name=name: self.said.append((name, value)))

    def picture(self, output="combined"):
        return os.path.join(self.output_folder, output + ".exr")

    def scene_snapshot(self, **args):
        args.setdefault("time", self.time)
        return self.scene.snapshot(**args)

    def done(self):
        self.ended = "done"

    def fail(self, why):
        self.ended = why


class Host:
    def __init__(self):
        self.asked = []

    def settings(self, link, values):
        self.asked.append(values)
        return [{"op": "clay", "mode": "normal"}]

    def comps(self, link, frame):
        return []

    def before(self, link):
        return [{"op": "region"}], [{"op": "region", "rel": [0, 0, 1, 0.5]}]


class FrameTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ex = Exchange(os.path.join(self.tmp.name, "bridge"))
        self.beat()
        self.open_scene = TimeScene()
        self.live = Live(self.open_scene, self.ex)
        self.live.follow = True
        self.settle, render_frame.SETTLE = render_frame.SETTLE, -1.0
        self.rest, render_frame.REST = render_frame.REST, -1.0
        self.read = 0

    def tearDown(self):
        render_frame.SETTLE, render_frame.REST = self.settle, self.rest
        self.tmp.cleanup()

    def beat(self):
        open(os.path.join(self.ex.out, "heartbeat"), "w").close()

    def new_ops(self):
        """The ops that went out since the last look."""
        names = sorted(os.listdir(self.ex.inbox))
        ops = []
        for name in names[self.read:]:
            with open(os.path.join(self.ex.inbox, name)) as f:
                ops += json.load(f)["ops"]
        self.read = len(names)
        return ops

    def octane(self, save=None, ok=True, **status):
        """Octane answers: its status, and a save it was asked for."""
        with open(os.path.join(self.ex.out, "status.json"), "w") as f:
            json.dump(dict({"gen": self.ex.gen}, **status), f)
        if save:
            if ok:
                open(save["path"], "w").close()
            with open(os.path.join(self.ex.out, "saved.json"), "w") as f:
                json.dump({"id": save["id"], "path": save["path"], "ok": ok, "error": None if ok else "disk full",
                           "spp": status.get("spp"), "maxSpp": status.get("maxSpp")}, f)

    def start(self, job):
        session = render_frame.Session(self.live, Host())
        session.add(job)
        session.tick()
        return session, self.new_ops()

    def test_a_frame_goes_out_in_full_size_and_ends_with_its_picture(self):
        job = Job(self.tmp.name)
        session, sent = self.start(job)
        names = [o["op"] for o in sent]
        self.assertEqual(names[:3], ["region", "clay", "reset"])
        self.assertEqual(next(o for o in sent if o["op"] == "settings")["res"], [320, 240])
        save = sent[-1]
        self.assertEqual((save["op"], save["when"], save["path"]), ("saveimage", "done", job.picture()))
        self.assertTrue(save["linear"] and save["force"])
        self.octane(spp=16, maxSpp=64)
        self.assertTrue(session.tick())
        self.assertIn(("progress", 0.25), job.said)
        [partial] = self.new_ops()
        self.assertEqual((partial["when"], partial["fmt"]), ("now", "png8"))
        self.octane(partial, spp=32, maxSpp=64)
        session.tick()
        self.assertIn(("partial", os.path.basename(partial["path"])), job.said)
        self.octane(save, spp=64, maxSpp=64)
        session.tick()
        self.assertEqual(job.ended, "done")
        self.assertEqual([v for k, v in job.said if k == "note"], ["64 samples"])

    def test_the_open_scene_and_other_commands_wait(self):
        job = Job(self.tmp.name)
        self.live.sync.solo, self.live.sync.scale = {"node": "1"}, 0.5
        session, sent = self.start(job)
        # the live link has its own scene and view back, to start over
        self.assertIs(self.live.scene, self.open_scene)
        self.assertEqual((self.live.follow, self.live.sync.solo, self.live.full), (True, {"node": "1"}, None))
        # nor does the live picture stay in the frame's full size
        self.assertEqual((self.live.sync.scale, self.live.sync.full_size), (0.5, False))
        self.live.send({"op": "clay", "mode": "clay"})
        self.assertEqual(self.new_ops(), [])
        self.octane(sent[-1])
        self.assertTrue(session.tick())
        self.assertFalse(session.tick())
        self.assertEqual(self.new_ops(), [{"op": "region", "rel": [0, 0, 1, 0.5]}, {"op": "clay", "mode": "clay"}])
        self.live.send({"op": "clay", "mode": "normal"})
        self.assertEqual(len(self.new_ops()), 1)

    def test_a_range_sends_only_what_changes(self):
        first, second = Job(self.tmp.name, 1), Job(self.tmp.name, 2)
        session, sent = self.start(first)
        self.octane(sent[-1])
        session.tick()
        session.add(second)
        session.tick()
        names = [o["op"] for o in self.new_ops()]
        self.assertNotIn("reset", names)
        self.assertNotIn("region", names)
        self.assertEqual(names[-1], "saveimage")

    def test_a_range_makes_no_pictures_meanwhile(self):
        job = Job(self.tmp.name)
        job.previews = False
        session, _ = self.start(job)
        self.octane(spp=16, maxSpp=64)
        session.tick()
        self.assertIn(("progress", 0.25), job.said)
        self.assertEqual(self.new_ops(), [])

    def test_motion_blur_is_sampled_from_the_jobs_scene(self):
        self.live.blur = (0.5, 2)
        job = Job(self.tmp.name, 5)
        _, sent = self.start(job)
        anim = next(o for o in sent if o["op"] == "animate")
        with open(os.path.join(self.ex.root, anim["file"])) as f:
            times = json.load(f)["times"]
        self.assertEqual(len(times), 3)
        self.assertEqual(self.open_scene.asked, 0)
        self.assertEqual(sent[-1]["op"], "saveimage")

    def test_finishing_early_keeps_what_is_there(self):
        job = Job(self.tmp.name)
        session, sent = self.start(job)
        self.octane(spp=64, maxSpp=64)
        session.tick()
        job.cancelled = True
        session.tick()
        [now] = self.new_ops()
        self.assertEqual((now["when"], now["id"], now["path"]), ("now", sent[-1]["id"], job.picture()))
        self.octane(now, spp=70, maxSpp=2048)
        session.tick()
        self.assertEqual(job.ended, "done")
        self.assertIn(("note", "70 of 2048 samples"), job.said)

    def test_a_frame_cancelled_at_once_leaves_no_save_behind(self):
        job = Job(self.tmp.name)
        session, sent = self.start(job)
        job.cancelled = True
        session.tick()          # Octane hasn't taken the batch yet
        self.assertEqual(self.new_ops(), [{"op": "saveimage", "when": "never", "id": sent[-1]["id"]}])
        self.assertEqual(job.ended, "done")

    def test_octanes_error_ends_the_frame(self):
        job = Job(self.tmp.name)
        session, sent = self.start(job)
        self.octane(sent[-1], ok=False)
        session.tick()
        self.assertIn("disk full", job.ended)

    def test_an_octane_that_is_gone_ends_the_frame(self):
        job = Job(self.tmp.name)
        session, _ = self.start(job)
        os.remove(os.path.join(self.ex.out, "heartbeat"))
        session.tick()
        self.assertIsNone(job.ended)
        session.frame.seen -= render_frame.GONE + 1
        session.tick()
        self.assertEqual(job.ended, "Octane stopped answering")

    def test_a_starting_octane_is_waited_for(self):
        os.remove(os.path.join(self.ex.out, "heartbeat"))
        job = Job(self.tmp.name)
        session, sent = self.start(job)
        self.assertEqual(sent, [])
        self.beat()
        session.tick()
        self.assertEqual(self.new_ops()[-1]["op"], "saveimage")

    def test_a_scene_without_a_camera_renders_the_view(self):
        job = Job(self.tmp.name)
        job.camera = {"projection": "perspective", "fov_degrees": 40.0,
                      "transform": [1, 0, 0, 5, 0, 1, 0, 6, 0, 0, 1, 7]}
        cam = render_frame.job_camera(job)
        self.assertEqual(cam["world"][3], [5, 6, 7, 1.0])
        self.assertEqual(cam["world"][0], [1, 0, 0, 0.0])
        self.assertAlmostEqual(cam["fov"], 51.8, 1)      # the width's angle of a 4:3 picture


if __name__ == "__main__":
    unittest.main()
