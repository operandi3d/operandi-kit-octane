# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
import json
import os
import struct
import sys
import tempfile
import unittest
import zlib

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from octane_bridge import viewtools  # noqa: E402

CAM = {"world": [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 5, 1]], "fov": 40.0,
       "projection": "perspective"}
QUAD = {"id": "q", "name": "Floor", "visible": True,
        "world": [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 1, 1]],
        "points": [(-1, -1, 0), (1, -1, 0), (1, 1, 0), (-1, 1, 0)],
        "polygons": [[0, 1, 2, 3]], "tags": ["Red"]}


def png(w, h, pixel, filt=1):
    rows = b""
    for y in range(h):
        line = b"".join(bytes(pixel(x, y)) for x in range(w))
        if filt == 1:        # sub: each byte minus the one a pixel to the left
            raw = bytearray(line)
            for i in range(len(raw) - 1, 2, -1):
                raw[i] = (raw[i] - raw[i - 3]) & 255
            line = bytes(raw)
        rows += bytes([filt]) + line

    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


class ViewToolsTest(unittest.TestCase):
    def test_a_click_in_the_middle_hits_the_quad(self):
        o, d = viewtools.camera_ray(CAM, {"width": 1920, "height": 1080}, 0.5, 0.5)
        hit = viewtools.pick([QUAD], o, d)
        self.assertEqual((hit["id"], hit["tag"]), ("q", "Red"))
        self.assertAlmostEqual(hit["depth"], 4.0, places=5)
        self.assertAlmostEqual(viewtools.focus_depth(CAM, o, d, hit["depth"]), 4.0, places=5)

    def test_a_click_beside_it_misses(self):
        o, d = viewtools.camera_ray(CAM, {"width": 1920, "height": 1080}, 0.98, 0.5)
        self.assertIsNone(viewtools.pick([QUAD], o, d))

    def test_a_hidden_mesh_is_not_picked(self):
        o, d = viewtools.camera_ray(CAM, {"width": 100, "height": 100}, 0.5, 0.5)
        self.assertIsNone(viewtools.pick([dict(QUAD, visible=False)], o, d))

    def test_the_top_of_the_picture_looks_up(self):
        _, d = viewtools.camera_ray(CAM, {"width": 100, "height": 100}, 0.5, 0.0)
        self.assertGreater(d[1], 0)

    def test_png_pixel_reads_filtered_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "f.png")
            with open(path, "wb") as f:
                f.write(png(4, 3, lambda x, y: (x * 60, y * 100, 7), filt=1))
            self.assertEqual(viewtools.png_pixel(path, 0.9, 0.9), (180, 200, 7))
            with open(path, "wb") as f:
                f.write(png(4, 3, lambda x, y: (x * 60, y * 100, 7), filt=0))
            self.assertEqual(viewtools.png_pixel(path, 0.3, 0.4), (60, 100, 7))

    def test_white_balance_makes_a_warm_pixel_neutral(self):
        wb = viewtools.white_balance([1.0, 1.0, 1.0], (255, 200, 150))
        self.assertAlmostEqual(max(wb), 1.0)
        self.assertGreater(wb[0], wb[1])
        self.assertGreater(wb[1], wb[2])
        self.assertEqual(viewtools.white_balance(wb, (128, 128, 128)), wb)

    def test_scales(self):
        self.assertEqual(viewtools.scale_value("-1280"), -1280.0)
        self.assertEqual(viewtools.scale_label(-1280.0), "-1280")
        self.assertEqual(viewtools.scale_label(0.5), "0.5")
        with self.assertRaises(ValueError):
            viewtools.scale_value("0")

    def test_view_files_are_written_only_when_they_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertTrue(viewtools.write_view(tmp, {"spp": 3}, {"live": True}))
            self.assertFalse(viewtools.write_view(tmp, {"spp": 3}, {"live": True}))
            with open(os.path.join(tmp, "ui", "view.json")) as f:
                self.assertEqual(json.load(f), {"spp": 3, "live": True,
                                                 "line": {"viewing": "Beauty", "state": "3"}})
            passes = [{"id": 0, "name": "Beauty"}, {"id": 5, "name": "Z"}]
            self.assertTrue(viewtools.write_passes(tmp, passes, "Z"))
            self.assertFalse(viewtools.write_passes(tmp, passes, "Z"))
            with open(os.path.join(tmp, "ui", "passes.json")) as f:
                # the form Operandi's [[view.choice]] file reads
                self.assertEqual(json.load(f), {"items": [{"label": "Beauty", "value": "Beauty"},
                                                          {"label": "Z", "value": "Z"}],
                                                "current": "Z"})
            self.assertTrue(viewtools.write_passes(tmp, passes, "gone"))


if __name__ == "__main__":
    unittest.main()
