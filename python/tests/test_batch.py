# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""The render batch: jobs queued, packed, reordered and shown."""
import json
import os
import sys
import tempfile
import time
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from octane_bridge.batch_queue import Batch  # noqa: E402


class BatchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.b = Batch(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_job_waits_once_its_scene_is_packed(self):
        job_id, orbx = self.b.add("Shot 1", "/r/a.####.png", "png8", 100, [], [0])
        self.assertEqual(self.b.state(job_id)["state"], "packing")
        self.assertFalse(self.b.mark_ready({"path": "/elsewhere.orbx"}))
        self.assertTrue(self.b.mark_ready({"path": orbx}))
        self.assertEqual(self.b.state(job_id)["state"], "waiting")
        self.assertEqual(self.b.lines(), ["1. Shot 1: waiting"])

    def test_the_order_changes_and_jobs_go(self):
        a, _ = self.b.add("A", "/r/a.png", "png8", 1, [], [0])
        b, _ = self.b.add("B", "/r/b.png", "png8", 1, [], [0])
        c, _ = self.b.add("C", "/r/c.png", "png8", 1, [], [0])
        self.assertTrue(self.b.move(c, -1))
        self.assertEqual(self.b.queue()["order"], [a, c, b])
        self.assertFalse(self.b.move(a, -1))      # first already
        self.b.remove(c)
        self.assertEqual(self.b.queue()["order"], [a, b])
        self.assertFalse(os.path.exists(self.b.job_dir(c)))

    def test_a_rendering_job_is_asked_to_stop(self):
        a, _ = self.b.add("A", "/r/a.png", "png8", 1, [0.0, 0.04], [0, 1])
        with open(os.path.join(self.b.job_dir(a), "state.json"), "w") as f:
            json.dump({"state": "rendering", "frame": 0, "frames": 2}, f)
        self.assertEqual(self.b.lines(), ["1. A: rendering 1/2"])
        self.b.remove(a)
        self.assertTrue(os.path.exists(os.path.join(self.b.job_dir(a), "stop")))
        self.assertEqual(self.b.queue()["order"], [])

    def test_the_worker_counts_as_running_while_it_beats(self):
        self.assertFalse(self.b.worker_alive())
        with open(os.path.join(self.b.dir, "worker.json"), "w") as f:
            json.dump({"alive": time.time()}, f)
        self.assertTrue(self.b.worker_alive())
        self.assertFalse(self.b.worker_alive(time.time() + 60))


class AddToBatchTest(unittest.TestCase):
    def setUp(self):
        self.panel, self.lists, self.ran = {}, {}, []
        fake = types.ModuleType("operandi")
        fake.CommandError = type("CommandError", (Exception,), {})
        fake.panel_get = lambda panel, key=None: self.panel.get(key)
        fake.panel_set = lambda panel, key, value: self.panel.__setitem__(key, value)
        fake.panel_choices = lambda panel, key, names: self.lists.__setitem__(key, list(names))
        fake.run = lambda name, **kw: self.ran.append((name, kw))
        self._old = sys.modules.get("operandi")
        sys.modules["operandi"] = fake
        import octane_bridge as kit
        from octane_bridge import Exchange, Live
        self.kit = kit
        self.tmp = tempfile.TemporaryDirectory()

        class Scene:
            def snapshot(self, geometry=None, time=None, lxo=False):
                return {"time": {"fps": 25.0, "start": 0.0, "end": 0.08, "current": 0.04},
                        "render": {"samples": 64}, "meshes": []}
        kit._live = Live(Scene(), Exchange(self.tmp.name), follow=False)
        kit._live.exchange.service_alive = lambda: True
        kit._batch_state.update(started=time.time(), lines=None, names=None)

    def tearDown(self):
        self.kit._live = None
        if self._old is None:
            sys.modules.pop("operandi", None)
        else:
            sys.modules["operandi"] = self._old
        self.tmp.cleanup()

    def test_add_packs_the_scene_and_lists_the_job(self):
        kit = self.kit
        out = os.path.join(self.tmp.name, "renders", "shot.####.exr")
        kit.addToBatch(name="Shot", path=out, animation="true")
        b = kit._batch()
        (job_id, job, st), = b.jobs()
        self.assertEqual((job["fmt"], job["samples"], job["frames"]), ("exr16", 64, [0, 1, 2]))
        self.assertEqual(st["state"], "packing")
        ex = kit._live.exchange
        sent = []
        for name in sorted(os.listdir(ex.inbox)):
            with open(os.path.join(ex.inbox, name)) as f:
                sent += json.load(f)["ops"]
        self.assertEqual(sent[-1]["op"], "export")
        self.assertEqual(sent[-1]["path"], job["orbx"])
        self.assertIn("1. Shot: packing", self.panel["status"])
        self.assertEqual(self.lists["selected"], ["1. Shot"])
        # the export reports: the job waits for the batch Octane
        with open(os.path.join(ex.out, "export.json"), "w") as f:
            json.dump({"path": job["orbx"]}, f)
        kit._sync_batch_panel()
        self.assertIn("1. Shot: waiting", self.panel["status"])

    def test_a_still_is_the_current_frame(self):
        self.kit.addToBatch(path=os.path.join(self.tmp.name, "still.png"))
        (_id, job, _st), = self.kit._batch().jobs()
        self.assertEqual((job["times"], job["frames"], job["name"]), ([], [1], "still.png"))

    def test_up_down_and_remove_from_the_panel(self):
        kit = self.kit
        for n in ("A", "B"):
            kit.addToBatch(name=n, path=os.path.join(self.tmp.name, n + ".png"))
        self.panel["selected"] = 1
        kit.batch("up")
        self.assertEqual(self.lists["selected"], ["1. B", "2. A"])
        self.assertEqual(self.panel["selected"], 0)
        kit.batch("remove", job="2")
        self.assertEqual(self.lists["selected"], ["1. B"])


if __name__ == "__main__":
    unittest.main()
