# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from octane_bridge import comp_ae, comp_masks, compositor, render_job  # noqa: E402


class DescriptionTest(unittest.TestCase):
    def comps(self):
        comps = []
        compositor.new_comp(comps, "Grade")
        c = comps[0]
        compositor.new_layer(c, "pass", "Beauty")
        compositor.new_layer(c, "pass", "Diffuse filter", "Add", 0.5)
        compositor.new_layer(c, "cryptomatte")
        compositor.new_layer(c, "contrast", amount=0.2)
        layers = c["layers"]
        compositor.add_effect(layers[1], "bloom")
        comp_masks.new_mask(layers[1], "ellipse")
        comp_masks.set_matte(layers, 1, 2, "luma")
        layers[1]["keys"] = ["opacity"]
        return comps

    def test_layers_footage_keys_and_mattes(self):
        pattern = "/r/shot.####.exr"
        values = {1: {"c1l2_opacity": 0.25}, 2: {"c1l2_opacity": 0.75}}
        d = comp_ae.describe(self.comps(), {"width": 1280, "height": 720, "fps": 25}, pattern, [1, 2],
                             lambda f: values[f])
        self.assertEqual((d["format"], d["width"], d["fps"], d["start"], d["end"]), (1, 1280, 25.0, 1, 2))
        layers = d["comps"][0]["layers"]
        self.assertEqual([l["kind"] for l in layers], ["pass", "pass", "cryptomatte", "contrast"])
        self.assertEqual(layers[0]["footage"], "/r/shot.0001.exr")
        self.assertEqual(layers[1]["footage"], "/r/passes/Diffuse filter/shot.0001.exr")
        self.assertEqual((layers[1]["blend"], layers[1]["opacity"]), ("Add", 0.5))
        self.assertEqual(layers[1]["keys"], {"opacity": [[1, 0.25], [2, 0.75]]})
        self.assertEqual(layers[1]["matte"], {"index": 2, "mode": "luma"})
        self.assertEqual(layers[1]["effects"][0]["kind"], "bloom")
        self.assertEqual(layers[1]["masks"][0]["src"], "ellipse")
        self.assertFalse(layers[3]["source"])
        self.assertEqual(layers[3]["amount"], 0.2)
        with tempfile.TemporaryDirectory() as tmp:
            path = comp_ae.write(os.path.join(tmp, "a", "shot.comps.json"), d)
            with open(path) as f:
                self.assertEqual(json.load(f), d)
        self.assertEqual(comp_ae.default_path("/r/shot.####.exr"), "/r/shot.comps.json")


class PassFilesTest(unittest.TestCase):
    def test_pass_files_go_into_a_folder_per_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            frame = os.path.join(tmp, "shot.0007.exr")
            src = os.path.join(tmp, "shot.0007_Diffuse.exr")
            for p in (frame, src):
                open(p, "w").close()
            out = render_job.sort_passes({"path": frame, "passFiles": [
                {"id": 3, "path": src}, {"id": 9, "path": os.path.join(tmp, "missing.exr")}]},
                {3: "Diffuse/filter"})
            self.assertEqual(out, [os.path.join(tmp, "passes", "Diffuse_filter", "shot.0007.exr")])
            self.assertTrue(os.path.isfile(out[0]))
            self.assertFalse(os.path.exists(src))

    def test_the_job_asks_octane_for_the_pass_files(self):
        class Scene:
            def snapshot(self):
                return {"time": {"fps": 24, "start": 0, "end": 1}, "render": {}}

        class Live:
            scene = Scene()
            follow = True
        with tempfile.TemporaryDirectory() as tmp:
            pattern = os.path.join(tmp, "f.####.exr")
            job = render_job.RenderJob(Live(), pattern, 0, 0, pass_names={0: "Beauty"})
            job.index = 0
            self.assertEqual(job.frame_ops()[-1]["layers"], "DiscreteFiles")
            plain = render_job.RenderJob(Live(), pattern, 0, 0)
            plain.index = 0
            self.assertNotIn("layers", plain.frame_ops()[-1])


if __name__ == "__main__":
    unittest.main()
