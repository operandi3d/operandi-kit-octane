# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Octane's picture in Operandi's Preview and 3D views (live_view.py)."""
import json
import os
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from octane_bridge import live_view, ops  # noqa: E402
from octane_bridge.exchange import Exchange  # noqa: E402
from octane_bridge.live import Live  # noqa: E402
from test_animation import TimeScene  # noqa: E402


def view(seq=1, size=(8, 4), x=0.0, **more):
    return dict({"cmd": "view", "seq": seq, "width": size[0], "height": size[1], "eye": [x, 0.0, 5.0],
                 "right": [1.0, 0.0, 0.0], "up": [0.0, 1.0, 0.0], "forward": [0.0, 0.0, -1.0],
                 "orthographic": False, "half": [1.0, 0.5], "near": 0.01, "far": 0.0}, **more)


class Session:
    def __init__(self):
        self.view, self.scene, self.paused, self.ended = None, 0, False, False
        self.queue, self.shown, self.said, self.failed = [], [], [], None

    def orders(self, wait=0.0):
        found, self.queue = self.queue, []
        for o in found:
            if o["cmd"] == "view":
                self.view = o
            elif o["cmd"] == "scene":
                self.scene = o["seq"]
            else:
                self.paused = o["cmd"] == "pause"
        return found

    def show(self, w, h, rgba, depth=None, finished=False):
        self.shown.append((w, h, bytes(rgba), self.view["seq"], self.scene, finished))

    def status(self, text):
        self.said.append(text)

    def fail(self, why):
        self.failed, self.ended = why, True


class LiveViewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ex = Exchange(os.path.join(self.tmp.name, "bridge"))
        open(os.path.join(self.ex.out, "heartbeat"), "w").close()
        self.link = Live(TimeScene(), self.ex, follow=False)
        self.link.resend()      # the live link goes on first
        self.session = Session()
        self.seq = 0
        self.lv = live_view.LiveView(self.session, self.link, True)

    def tearDown(self):
        self.tmp.cleanup()

    def octane(self, gen=None, spp=1, most=64, paused=False):
        gen = self.ex.gen if gen is None else gen
        with open(os.path.join(self.ex.out, "status.json"), "w") as f:
            json.dump({"gen": gen, "spp": spp, "maxSpp": most, "boot": 1, "paused": paused}, f)

    def frame(self, w=2, h=2, rgba=None):
        """A frame in the shared file, as the service writes it."""
        self.seq += 1
        rgba = rgba or bytes(range(w * h * 4))
        with open(os.path.join(self.ex.out, "frame.shm"), "wb") as f:
            f.write(b"OPKF" + struct.pack("<IQIIQ", 1, self.seq, 0, 0, len(rgba)) + b"\0" * 32)
            f.write(struct.pack("<IIIIQ", w, h, 1, 0, self.seq) + b"\0" * 8 + rgba)

    def tick(self, *orders):
        self.session.queue += orders
        self.lv.step()
        self.lv.before()
        self.link.tick()
        self.lv.after()

    def sent(self, name):
        found = []
        for f in sorted(os.listdir(self.ex.inbox)):
            with open(os.path.join(self.ex.inbox, f)) as fh:
                found += [o for o in json.load(fh)["ops"] if o["op"] == name]
        return found

    def test_the_view_is_octanes_camera_at_its_own_size(self):
        self.octane()
        self.tick(view(size=(800, 600)), {"cmd": "scene", "seq": 1})
        self.link.sync.scale = 0.5
        self.assertEqual(self.sent("settings")[-1]["res"], ops.preview_resolution({"width": 800, "height": 600}, 0.5))
        cam = self.sent("camera")[-1]
        self.assertEqual((cam["pos"], round(cam["fov"], 6)), ([0.0, 0.0, 5.0], 90.0))
        self.assertEqual(cam["target"], [0.0, 0.0, 0.0])      # the render camera's focus: it stands there too

    def test_the_view_says_how_many_samples_it_has(self):
        self.octane(0)
        self.tick(view(1), {"cmd": "scene", "seq": 1})
        self.octane()
        self.lv.step()
        self.assertEqual(self.session.said, [])     # no picture of this view yet
        self.frame()
        self.octane(spp=5)
        self.lv.step()
        self.lv.step()
        self.assertEqual(self.session.said, ["5 of 64 samples"])    # once
        self.octane(spp=9, paused=True)
        self.lv.step()
        self.octane(spp=64, paused=True)
        self.lv.step()
        self.assertEqual(self.session.said[1:], ["Paused at 9 of 64 samples", "64 of 64 samples"])
        self.tick(view(2, x=1.0))
        self.lv.step()
        self.assertEqual(self.session.said[3:], [""])   # the numbers are of the view before

    def test_a_flat_view(self):
        cam = live_view.camera(view(orthographic=True, half=[3.0, 1.5]))
        op = ops.camera_op(cam, {})
        self.assertTrue(op["orthographic"])
        self.assertEqual(op["scale"], 6.0)

    def test_the_render_cameras_view_keeps_its_depth_of_field(self):
        world = live_view.camera(view())["world"]
        scene_cam = {"id": 7, "world": world, "aperture_radius": 0.02, "focus_distance": 3.0}
        self.assertEqual(live_view.camera(view(), scene_cam)["aperture_radius"], 0.02)
        self.assertEqual(live_view.camera(view(x=0.1), scene_cam)["aperture_radius"], 0.0)

    def test_a_frame_is_shown_for_the_view_it_was_made_for(self):
        self.frame()                        # the last session's
        self.octane(0)
        self.tick(view(1), {"cmd": "scene", "seq": 1})
        self.lv.step()
        self.assertEqual(self.session.shown, [])        # not taken over yet
        self.octane()
        self.lv.step()
        self.assertEqual(self.session.shown, [])        # taken over, the picture is still the old one
        self.frame()
        self.lv.step()
        rows = bytes(range(16))
        self.assertEqual(self.session.shown, [(2, 2, rows[8:] + rows[:8], 1, 1, False)])
        self.tick(view(2, x=1.0))
        self.frame()                        # still of the view before
        self.lv.step()
        self.assertEqual([s[3] for s in self.session.shown], [1, 1])
        self.octane()
        self.lv.step()
        self.frame()
        self.octane(spp=64)
        self.lv.step()
        self.assertEqual((self.session.shown[-1][3], self.session.shown[-1][5]), (2, True))
        self.assertEqual(self.session.view["seq"], 2)
        count = len(self.session.shown)
        self.lv.step()
        self.assertEqual(len(self.session.shown), count)    # nothing new

    def test_a_scene_that_changes_nothing_for_octane_finishes_too(self):
        self.octane()
        self.tick(view(1), {"cmd": "scene", "seq": 1})
        self.octane()
        self.lv.step()
        self.frame()
        self.octane(spp=64)
        self.lv.step()
        self.assertTrue(self.session.shown[-1][5])
        self.tick({"cmd": "scene", "seq": 2})
        self.lv.step()
        self.assertEqual(self.session.shown[-1][3:], (1, 2, True))

    def test_pause(self):
        self.octane()
        self.tick(view(1), {"cmd": "pause"})
        self.octane()
        self.tick({"cmd": "resume"})
        self.assertEqual([o["action"] for o in self.sent("render")], ["pause", "resume"])

    def test_the_end_gives_the_camera_back(self):
        self.octane()
        self.tick(view(1))
        self.assertTrue(self.link.free)
        self.lv.end(live_view.ONE_VIEW)
        self.assertFalse(self.link.free)
        self.lv._follow()
        self.assertEqual((self.session.failed, self.lv.over), (live_view.ONE_VIEW, True))

    def test_an_octane_that_is_gone(self):
        self.octane()
        self.tick(view(1))
        self.octane()
        self.lv.step()
        self.frame()
        self.lv.step()
        os.remove(os.path.join(self.ex.out, "heartbeat"))
        self.lv.seen -= live_view.GONE + 1
        self.lv.step()
        self.assertEqual(self.lv.why, "Octane stopped answering")


if __name__ == "__main__":
    unittest.main()
