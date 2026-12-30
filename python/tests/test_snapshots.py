# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Render snapshots and Compare in the render view (snapshots.py)."""
import json
import os
import struct
import sys
import tempfile
import time
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from octane_bridge import snapshots, viewtools  # noqa: E402

RED, BLUE = b"\xff\x00\x00\xff", b"\x00\x00\xff\xff"
W, H = 40, 20


def write_shared(root, rgba, w=W, h=H, seq=1):
    """out/frame.shm as the service writes it (SVC.writeShared)."""
    slot, capacity = seq % 2, w * h * 4
    path = os.path.join(root, "out", "frame.shm")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    slots = [bytes(32 + capacity)] * 2
    slots[slot] = struct.pack("<IIIIQ", w, h, 1, 0, seq) + bytes(8) + rgba
    with open(path, "wb") as f:
        f.write(b"OPKF" + struct.pack("<IQIIQ", 1, seq, slot, 0, capacity) + bytes(32)
                + b"".join(slots))


class CompareTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.join(self.tmp.name, "bridge")
        self._folder = snapshots.SNAPSHOTS
        snapshots.SNAPSHOTS = os.path.join(self.tmp.name, "snapshots")

    def tearDown(self):
        snapshots.SNAPSHOTS = self._folder
        self.tmp.cleanup()

    def shown(self):
        return snapshots.read_picture(os.path.join(self.root, "ui", "frame.bmp"))

    def pixel(self, x, y):
        """Of ui/frame.bmp, y from the top."""
        w, h, rgba = self.shown()
        at = ((h - 1 - y) * w + x) * 4
        return rgba[at:at + 4]

    def test_a_snapshot_comes_back_as_it_was(self):
        rgba = os.urandom(W * H * 4)
        write_shared(self.root, rgba)
        self.assertEqual(snapshots.keep(self.root), "Snapshot 1")
        self.assertEqual(snapshots.read_picture(snapshots.path_of("Snapshot 1")), (W, H, rgba))
        self.assertEqual(snapshots.keep(self.root, "Warm: light/1"), "Warm light 1")
        self.assertEqual(snapshots.keep(self.root, "Warm light 1"), "Warm light 1 1")
        self.assertEqual(snapshots.keep(self.root, "Newest"), "Newest 1")

    def test_no_frame_keeps_nothing(self):
        self.assertIsNone(snapshots.keep(self.root))
        self.assertEqual(snapshots.names(), [])

    def test_the_line_splits_left_and_right_and_top_and_bottom(self):
        write_shared(self.root, RED * (W * H))
        snapshots.keep(self.root)
        write_shared(self.root, BLUE * (W * H), seq=2)
        c = snapshots.Compare()
        self.assertFalse(c.write(self.root))        # off
        c.on, c.position = True, 0.25
        self.assertTrue(c.write(self.root))
        self.assertEqual((self.pixel(3, 5), self.pixel(20, 5)), (RED, BLUE))
        self.assertEqual(self.pixel(10, 5), snapshots.LINE)
        c.direction = 1
        self.assertTrue(c.write(self.root))
        self.assertEqual((self.pixel(30, 1), self.pixel(30, 12)), (RED, BLUE))
        self.assertEqual(self.pixel(30, 5), snapshots.LINE)
        for direction in (0, 1):
            for position, colour in ((0.0, BLUE), (1.0, RED)):
                c.direction, c.position = direction, position
                self.assertTrue(c.write(self.root))
                self.assertEqual(self.shown()[2], colour * (W * H))

    def test_every_position_gives_a_whole_picture(self):
        kept, now = RED * (W * H), BLUE * (W * H)
        for direction in (0, 1):
            for k in range(W + 1):
                got = snapshots.composed(kept, now, W, H, k / float(W), direction)
                self.assertEqual(len(got), W * H * 4)

    def test_it_writes_again_only_for_a_new_frame_or_line(self):
        write_shared(self.root, RED * (W * H))
        snapshots.keep(self.root)
        c = snapshots.Compare()
        c.on = True
        c.write(self.root)
        path = os.path.join(self.root, "ui", "frame.bmp")
        first = os.stat(path).st_ino, os.stat(path).st_mtime_ns
        c.write(self.root)
        self.assertEqual((os.stat(path).st_ino, os.stat(path).st_mtime_ns), first)
        write_shared(self.root, BLUE * (W * H), seq=2)
        c.write(self.root)
        self.assertEqual(self.pixel(35, 3), BLUE)

    def test_the_idle_picture_in_between_is_replaced(self):
        write_shared(self.root, RED * (W * H))
        snapshots.keep(self.root)
        c = snapshots.Compare()
        c.on = True
        c.write(self.root)
        self.assertTrue(viewtools.write_display(self.root, False, {"width": W, "height": H}))
        self.assertNotEqual(self.shown()[0], W)
        self.assertTrue(c.write(self.root))
        self.assertEqual(self.shown()[0], W)

    def test_another_preview_size_lines_up(self):
        half = b"".join(RED * 10 + BLUE * 10 for _ in range(10))
        big = snapshots.fitted((20, 10, half), 40, 20)
        self.assertEqual(big, (RED * 20 + BLUE * 20) * 20)
        # another shape: whole, centred, on black
        wide = snapshots.fitted((20, 10, half), 40, 40)
        rows = [wide[y * 160:(y + 1) * 160] for y in range(40)]
        self.assertEqual(rows[0], snapshots.EDGE * 40)
        self.assertEqual(rows[20], RED * 20 + BLUE * 20)
        self.assertEqual(len(wide), 40 * 40 * 4)

    def test_newest_follows_and_a_chosen_one_stays(self):
        write_shared(self.root, RED * (W * H))
        for k in (1, 2):
            snapshots.keep(self.root)
            os.utime(snapshots.path_of("Snapshot %d" % k), (k, k))
        c = snapshots.Compare()
        self.assertEqual(c.name(), "Snapshot 2")
        c.snapshot = "Snapshot 1"
        self.assertEqual(c.name(), "Snapshot 1")
        snapshots.write_list(self.root, c)
        with open(os.path.join(self.root, "ui", "snapshots.json")) as f:
            doc = json.load(f)
        self.assertEqual([i["value"] for i in doc["items"]], ["Newest", "Snapshot 2", "Snapshot 1"])
        self.assertEqual(doc["current"], "Snapshot 1")


class CommandTest(unittest.TestCase):
    """The commands with a live link on and a made-up Octane."""

    def setUp(self):
        self.panel = {"position": 50.0, "direction": 0, "name": ""}
        fake = types.ModuleType("operandi")
        fake.CommandError = type("CommandError", (Exception,), {})
        fake.panel_get = lambda panel, key=None: self.panel.get(key)
        fake.panel_set = lambda panel, key, value: self.panel.__setitem__(key, value)
        self._old = sys.modules.get("operandi")
        sys.modules["operandi"] = self.operandi = fake
        import octane_bridge as kit
        self.kit = kit
        self.mod = kit.snapshots
        self.tmp = tempfile.TemporaryDirectory()
        self._folder = self.mod.SNAPSHOTS
        self.mod.SNAPSHOTS = os.path.join(self.tmp.name, "snapshots")
        self.root = os.path.join(self.tmp.name, "bridge")
        kit._live = kit.Live(None, kit.Exchange(self.root))
        kit._timer, kit._since_gen = object(), 1
        kit._compare = self.mod.Compare()
        self.octane(RED, 1)

    def tearDown(self):
        self.kit._live = self.kit._timer = None
        self.kit._since_gen = 0
        self.kit._compare = self.mod.Compare()
        self.mod.SNAPSHOTS = self._folder
        if self._old is None:
            sys.modules.pop("operandi", None)
        else:
            sys.modules["operandi"] = self._old
        self.tmp.cleanup()

    def octane(self, colour, seq):
        out = os.path.join(self.root, "out")
        write_shared(self.root, colour * (W * H), seq=seq)
        with open(os.path.join(out, "status.json"), "w") as f:
            json.dump({"gen": 1, "frameGen": 1, "frame": seq, "width": W, "height": H}, f)
        with open(os.path.join(out, "heartbeat"), "w") as f:
            f.write(str(time.time()))

    def view(self):
        with open(os.path.join(self.root, "ui", "view.json")) as f:
            return json.load(f)

    def side(self, x):
        w, h, rgba = self.mod.read_picture(os.path.join(self.root, "ui", "frame.bmp"))
        return rgba[x * 4:x * 4 + 4]

    def test_keep_compare_drag_and_off(self):
        self.kit.snapshot()
        self.octane(BLUE, 2)
        self.kit.compare()
        self.assertEqual((self.view()["compare"], self.view()["frameCurrent"]), (True, False))
        self.assertIsNone(self.view()["click"])
        self.assertEqual((self.side(2), self.side(37)), (RED, BLUE))
        self.assertIn("Left: Snapshot 1", self.panel["status"])
        self.panel["position"] = 90.0       # dragged in the panel
        self.kit._compare_tick()
        self.assertEqual(self.side(30), RED)
        self.panel["direction"] = 1
        self.kit._compare_tick()
        self.assertIn("Top: Snapshot 1", self.panel["status"])
        self.kit.compare()
        self.assertEqual((self.view()["compare"], self.view()["frameCurrent"]), (False, True))

    def test_a_click_places_the_line(self):
        self.kit.snapshot()
        self.octane(BLUE, 2)
        self.kit.compareLine(x="0.8", y="0.1")
        self.assertEqual(self.panel["position"], 80.0)
        self.assertEqual((self.side(29), self.side(36)), (RED, BLUE))
        self.panel["direction"] = 1
        self.kit.compareLine(x="0.8", y="0.1")
        self.assertEqual(self.panel["position"], 10.0)

    def test_it_says_what_is_missing(self):
        with self.assertRaises(self.operandi.CommandError):
            self.kit.compare()              # no snapshot
        self.kit._timer = None
        with self.assertRaises(self.operandi.CommandError):
            self.kit.snapshot()             # the frame may be another scene's
        self.assertEqual(self.mod.names(), [])

    def test_with_the_link_off_the_view_is_idle_not_a_comparison(self):
        self.kit.snapshot()
        self.kit.compare(on="true")
        self.kit._timer = None
        self.kit._write_view()
        self.assertNotEqual(self.mod.read_picture(
            os.path.join(self.root, "ui", "frame.bmp"))[0], W)

    def test_delete_takes_a_chosen_snapshot_only(self):
        self.kit.snapshot(name="A")
        with self.assertRaises(self.operandi.CommandError):
            self.kit.deleteSnapshot()       # Newest
        self.kit.compare(value="A")
        self.kit.deleteSnapshot()
        self.assertEqual(self.mod.names(), [])
        self.assertFalse(self.kit._compare.on)
        self.assertTrue(self.view()["frameCurrent"])


if __name__ == "__main__":
    unittest.main()
