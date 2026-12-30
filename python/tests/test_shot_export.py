# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Shots of the shot list as render targets of one ORBX."""
import contextlib
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from octane_bridge import Exchange, Live, shot_export as se  # noqa: E402
from octane_bridge.pass_export import PassError  # noqa: E402
from test_pass_export import FakeScene  # noqa: E402

CSV = ("code,name,frames,camera,status,note,render,Finish,Light,action:Bottle,client\n"
       "SH010,\"Turn, slow\",1-24,Cam_A,,,yes,Red,Day,Spin,ACME\n"
       "PS100,Stills,5,Cam_A,,,yes,Red|Wood,Day|Night,none,\n"
       "SH900,,1-9,,,,no,,,,\n")


def host(line):
    with open(line.split("path:{")[1].split("}")[0], "w", encoding="utf-8") as f:
        f.write(CSV)


class ListTests(unittest.TestCase):
    def setUp(self):
        self.head, self.rows = se.read_list(host)
        self.columns = se.pass_columns(self.head, lambda name: name != "client")

    def test_the_ticked_shots_or_the_ones_named(self):
        self.assertEqual([r["code"] for r in se.chosen(self.rows)], ["SH010", "PS100"])
        self.assertEqual([r["code"] for r in se.chosen(self.rows, ["sh900"])], ["SH900"])
        for rows, codes in (([], ()), (self.rows, ["SH5"]), (self.rows[2:], ())):
            with self.assertRaises(PassError):
                se.chosen(rows, codes)

    def test_actors_and_free_columns_are_no_pass_groups(self):
        self.assertEqual(self.columns, ["Finish", "Light"])

    def test_a_render_target_per_combination(self):
        targets = se.plan(self.rows[:2], self.columns)
        self.assertEqual([t["name"] for t in targets],
                         ["SH010_Red_Day", "PS100_Red_Day", "PS100_Red_Night", "PS100_Wood_Day", "PS100_Wood_Night"])
        self.assertEqual(targets[0]["passes"], [])      # entering the shot picks them
        self.assertEqual(se.enter_lines(targets[2]),
                         ["operandi.shot.enter shot:{PS100}", "operandi.pass.activate group:{Finish} pass:{Red}",
                          "operandi.pass.activate group:{Light} pass:{Night}"])

    def test_two_targets_of_one_name_are_refused(self):
        with self.assertRaises(PassError):
            se.plan([self.rows[0], self.rows[0]], self.columns)


class ShotScene(FakeScene):
    """The camera runs in the first shot and stands in the second."""

    def __init__(self):
        super().__init__()
        self.start, self.end, self.speed = 1 / 24, 4 / 24, 1.0

    def snapshot(self, geometry=None, time=None, **options):
        self.x = self.speed * (self.start if time is None else time)
        snap = super().snapshot(geometry, time, **options)
        snap["time"].update(start=self.start, end=self.end)
        return snap


class ExportTests(unittest.TestCase):
    def test_each_shot_is_kept_with_its_own_animation(self):
        with tempfile.TemporaryDirectory() as folder:
            scene = ShotScene()
            link = Live(scene, Exchange(folder), follow=True)
            targets = [{"name": "SH010", "code": "SH010", "title": "", "passes": []},
                       {"name": "SH020", "code": "SH020", "title": "Still", "passes": []}]

            def switch(target):
                if target["code"] == "SH020":
                    scene.start = scene.end = 7 / 24
                    scene.speed = 0.0
            ops = se.ops(link, targets, switch, "/r/s.orbx")
            snaps = [o for o in ops if o["op"] == "passsnap"]
            self.assertEqual([s["name"] for s in snaps], ["SH010", "SH020"])
            with open(os.path.join(folder, snaps[0]["animation"])) as f:
                anim = json.load(f)
            self.assertEqual([round(t * 24) for t in anim["times"]], [1, 2, 3, 4])
            self.assertIn("pos", anim["camera"])
            self.assertNotIn("animation", snaps[1])
            self.assertEqual([t["frames"] for t in targets], [(1, 4), (7, 7)])
            self.assertEqual((ops[-1]["op"], ops[-1]["shots"], ops[-1]["fps"]), ("export", True, 24.0))
            self.assertIs(link.scene, scene)
            with open(se.write_table(os.path.join(folder, "s.orbx"), targets, 24.0)) as f:
                self.assertIn("SH020\t7\t7\tStill\n", f.read())

    def test_every_shot_starts_from_the_scene_as_it_is(self):
        class Operandi:
            def __init__(self):
                self.mark, self.ran = 0, []

            def history(self):
                return {"mark": self.mark}

            def scene_snapshot(self, _geometry=None):
                return {"time": {"current": 0.5}}

            def undo_group(self, _name):
                return contextlib.nullcontext()

            def run(self, line):
                self.ran.append(line)
                self.mark += line.startswith("operandi.shot")

            def undo(self):
                self.ran.append("undo")
                self.mark -= 1
        op = Operandi()
        with self.assertRaises(RuntimeError):
            with se.Entered(op, []) as entered:
                entered.switch({"code": "A", "passes": []})
                entered.switch({"code": "B", "passes": []})
                raise RuntimeError
        back = ["undo", "operandi.time.set time:0.5"]
        self.assertEqual(op.ran, ["operandi.shot.enter shot:{A}"] + back + ["operandi.shot.enter shot:{B}"] + back)

    def test_a_mesh_stored_per_frame_gets_its_smaller_files(self):
        folder = tempfile.mkdtemp()
        os.makedirs(folder + "/meshes")
        n = 40
        rows = ["v %.6f %.6f 0.0" % (x / 7, y / 7) for y in range(n) for x in range(n)]
        rows += ["f %d %d %d %d" % (i + 1, i + 2, i + n + 2, i + n + 1)
                 for y in range(n - 1) for i in range(y * n, y * n + n - 1)]
        for name in ("a", "b", "cage"):
            with open(folder + "/meshes/%s.obj" % name, "w", encoding="utf-8") as f:
                f.write("\n".join(rows) + "\n")
        live = Live(FakeScene(), Exchange(folder))
        anim = {"meshes": {"1": {"files": ["meshes/a.obj", "meshes/b.obj"]},
                           "2": {"files": ["meshes/cage.obj"], "subd": 2}}}
        small = live.sync.compact_meshes(anim)
        self.assertEqual(small, {"meshes/a.obj": "meshes/a.fbx", "meshes/b.obj": "meshes/b.fbx"})


if __name__ == "__main__":
    unittest.main()
