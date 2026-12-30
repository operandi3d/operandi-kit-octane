# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
import os
import struct
import sys
import tempfile
import unittest
import zlib

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from octane_bridge import comp_image, comp_menu, comp_time, compositor  # noqa: E402


def near(a, b):
    return all(abs(x - y) < 1e-9 for ra, rb in zip(a, b) for x, y in zip(ra, rb))


class PlacementTest(unittest.TestCase):
    def test_a_frame_sized_image_in_the_middle_maps_one_to_one(self):
        self.assertTrue(near(comp_image.uv_matrix({}, (1920, 1080)), [[1, 0, 0], [0, 1, 0]]))

    def test_moving_right_moves_the_image_right(self):
        m = comp_image.uv_matrix({"posX": 25.0}, (1000, 500))
        self.assertTrue(near(m, [[1, 0, 0.25], [0, 1, 0]]))
        down = comp_image.uv_matrix({"posY": 10.0}, (1000, 500))    # y down, v up
        self.assertTrue(near(down, [[1, 0, 0], [0, 1, -0.1]]))

    def test_its_own_size_and_scale_and_a_quarter_turn(self):
        m = comp_image.uv_matrix({"scale": 50.0}, (1000, 500), (500, 250))
        self.assertTrue(near(m, [[0.25, 0, 0.375], [0, 0.25, 0.375]]))
        turned = comp_image.uv_matrix({"rotation": 90.0}, (1000, 1000))
        # the frame's centre stays the image's centre
        u = turned[0][0] * 0.5 + turned[0][1] * 0.5 + turned[0][2]
        v = turned[1][0] * 0.5 + turned[1][1] * 0.5 + turned[1][2]
        self.assertAlmostEqual(u, 0.5)
        self.assertAlmostEqual(v, 0.5)
        # image UV -> frame UV (how Octane reads it): a clockwise quarter turn
        # takes the image's right edge (u up) to the frame's bottom (v down)
        self.assertTrue(near(turned, [[0, 1, 0], [-1, 0, 1]]))

    def test_png_size_from_its_header_and_the_layer_menu(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "a.png")
            raw = b"".join(b"\x00" + b"\x00\x00\x00" * 3 for _ in range(2))
            ihdr = struct.pack(">IIBBBBB", 3, 2, 8, 2, 0, 0, 0)
            def chunk(t, data):
                return struct.pack(">I", len(data)) + t + data + struct.pack(">I", zlib.crc32(t + data))
            with open(path, "wb") as f:
                f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw))
                        + chunk(b"IEND", b""))
            self.assertEqual(comp_image.image_size(path), (3, 2))
            comps = []
            c = comps[compositor.new_comp(comps)]
            at = compositor.new_layer(c, "image")
            compositor.update_layer(c["layers"][at], file=path)
            layer = c["layers"][at]
            self.assertEqual(tuple(layer["size"]), (3, 2))
            keys = [f["key"] for f in comp_menu.property_fields(layer)]
            for k in comp_image.PLACEMENT_KEYS:
                self.assertIn(k, keys)
            self.assertEqual(comp_time.channel_spec("rotation")[1], "float")
            op, _ = compositor.comps_op(comps, [], None, (300, 200))
            e = op["comps"][0]["layers"][0]
            self.assertEqual((e["nt"], e["imageFile"]), (compositor.P + "BLEND_TEXTURE", path))
            self.assertTrue(near(e["uvMatrix"], [[0.01, 0, 0.495], [0, 0.01, 0.495]]))


class FollowTest(unittest.TestCase):
    # a camera at z 10 looking down -Z, 90 degrees across a 2:1 frame
    CAM = {"world": [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 10, 1]], "fov": 90.0}
    RENDER = {"width": 200, "height": 100}

    def test_a_locator_is_placed_where_the_camera_sees_it(self):
        self.assertEqual(comp_image.project(self.CAM, self.RENDER, (0, 0, 0)), (0.0, -0.0))
        x, y = comp_image.project(self.CAM, self.RENDER, (5, 0, 0))    # half way to the right edge
        self.assertAlmostEqual(x, 25.0)
        x, y = comp_image.project(self.CAM, self.RENDER, (0, 2.5, 0))  # up: y down is negative
        self.assertAlmostEqual(y, -25.0)
        self.assertIsNone(comp_image.project(self.CAM, self.RENDER, (0, 0, 20)))    # behind

    def test_a_following_layer_takes_the_locators_place(self):
        snap = {"camera": self.CAM, "render": self.RENDER,
                "locators": [{"id": 7, "name": "Null", "world": [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0],
                                                                  [5, 0, 0, 1]]}]}
        self.assertAlmostEqual(comp_image.follow({"follow": "7"}, snap)[0], 25.0)
        self.assertIsNone(comp_image.follow({}, snap))
        comp_menu.LOCATORS[:] = [("7", "Null")]
        try:
            self.assertEqual(comp_menu.locator_id("Null"), "7")
            self.assertIsNone(comp_menu.locator_id("None"))
        finally:
            comp_menu.LOCATORS[:] = []



if __name__ == "__main__":
    unittest.main()
