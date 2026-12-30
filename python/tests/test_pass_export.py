# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Render passes as one ORBX, and the small mesh files it carries."""
import contextlib
import os
import struct
import sys
import tempfile
import unittest
import zlib

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from octane_bridge import Exchange, Live, fbxfile, objfile, pass_export as pe  # noqa: E402

CSV = "\ufeff# pass group,Finish\nchannel,default,Red,Blue\n7:visible,Default,No,Yes\nBody:diffCol.R,0.5,1,0\n"
FINISH = {"name": "Finish", "passes": ["Red", "Blue"], "channels": ["7:visible"]}
VIEW = {"name": "View", "passes": ["Front", "Detail"], "channels": []}


class PlanTests(unittest.TestCase):
    def test_a_group_is_read_from_operandis_csv(self):
        self.assertEqual(pe.parse_csv(CSV), ("Finish", ["Red", "Blue"], ["7:visible", "Body:diffCol.R"]))

    def test_groups_are_asked_for_by_name_and_nothing_is_left_behind(self):
        lines = []

        def host(line):
            lines.append(line)
            with open(line.split("path:{")[1].split("}")[0], "w", encoding="utf-8") as f:
                f.write(CSV)
        self.assertEqual(pe.read_groups(host)[0]["passes"], ["Red", "Blue"])
        pe.read_groups(host, ["Finish"])
        self.assertNotIn("group:", lines[0])
        self.assertIn("group:{Finish}", lines[1])
        self.assertFalse(os.path.exists(os.path.dirname(lines[1].split("path:{")[1].split("}")[0])))

    def test_every_combination_is_a_frame_the_last_group_fastest(self):
        _, frames = pe.plan([FINISH, VIEW])
        self.assertEqual([f["label"] for f in frames],
                         ["Red + Front", "Red + Detail", "Blue + Front", "Blue + Detail"])
        self.assertEqual([f["picks"] for f in frames], [[0, 0], [0, 1], [1, 0], [1, 1]])

    def test_only_the_passes_named(self):
        kept, frames = pe.plan([FINISH, VIEW], ["Blue"])
        self.assertEqual([f["label"] for f in frames], ["Blue + Front", "Blue + Detail"])
        self.assertEqual(kept[0]["passes"], ["Blue"])

    def test_what_cannot_work_is_said(self):
        for groups, only in (([], ()), ([FINISH], ["Green"]),
                             ([dict(FINISH, passes=[])], ()), ([dict(FINISH, passes=["A", "A"])], ()),
                             ([dict(FINISH, passes=[str(i) for i in range(1001)])], ())):
            with self.assertRaises(pe.PassError):
                pe.plan(groups, only)

    def test_no_hide_children_hides_what_is_below(self):
        items = [{"id": 1, "display_visible": "No (Hide Children)"}, {"id": 2, "parent": 1},
                 {"id": 3, "parent": 2}, {"id": 4, "display_visible": "No"}, {"id": 5, "parent": 4}]
        self.assertEqual(pe.hidden_items(items, {1, 4}), {1, 2, 3, 4})
        self.assertEqual(pe.hidden_items(items, {4}), {4})      # 1 isn't in a pass group
        self.assertEqual(pe.visible_ids([FINISH]), {7})


class FakeScene:
    """A cube and a handle; the passes move the camera and hide the handle."""

    def __init__(self):
        self.x = 0.0

    def snapshot(self, geometry=None, time=None, **_):
        world = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]
        meshes = [{"id": i, "visible": True, "world": world, "revision": "r%d" % i} for i in (6, 7)]
        for m in meshes:
            if geometry is not None and m["id"] in geometry:
                m.update(points=[(0, 0, m["id"]), (1, 0, 0), (0, 1, 0)], polygons=[[0, 1, 2]],
                         tags=["Default"], normals=[(0, 0, 1)] * 3)
        return {"time": {"current": 0.0, "fps": 24.0}, "render": {"width": 640, "height": 480},
                "camera": {"world": world[:3] + [[self.x, 0, 5, 1]], "fov": 40.0, "projection": "perspective",
                           "lens_shift": [0, 0], "focus_distance": 5.0, "dof": False, "aperture_radius": 0.0},
                "materials": {}, "environment": None, "meshes": meshes}


class CollectTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.scene = FakeScene()
        self.link = Live(self.scene, Exchange(self.tmp.name), follow=True)

    def tearDown(self):
        self.tmp.cleanup()

    def switch(self, frame):
        self.scene.x = float(frame["picks"][1])
        return {7} if frame["picks"][0] == 0 else set()

    def test_the_ops_of_an_export(self):
        groups, frames = pe.plan([FINISH, VIEW])
        ops = pe.Collector(self.link, groups, frames, self.switch).ops("/r/p.orbx")
        names = [o["op"] for o in ops]
        self.assertEqual(names.count("passsnap"), 4)
        self.assertEqual(names.count("objects"), 1)         # the scene goes over once
        self.assertLess(names.index("passclear"), names.index("passsnap"))
        items = next(o for o in ops if o["op"] == "objects")["items"]
        self.assertEqual({o["id"]: o.get("vis") for o in items}, {"6": None, "7": False})
        self.assertEqual([o["items"][0]["on"] for o in ops if o["op"] == "visibility"], [True])
        last = ops[-1]
        self.assertEqual((last["op"], last["passKeys"], last["fps"]), ("export", True, 24.0))
        self.assertEqual(last["passPicks"], [[1, 1], [1, 2], [2, 1], [2, 2]])
        self.assertEqual(last["passGroups"][1], {"name": "View", "passes": ["Front", "Detail"]})
        # the live link is as it was
        self.assertTrue(self.link.follow)
        self.assertIs(self.link.scene, self.scene)
        self.assertEqual(self.link.sync.keyed_vis, set())

    def test_the_scene_is_put_back_even_after_an_error(self):
        class Operandi:
            marks, undone, ran = 0, 0, []

            def history(self):
                return {"mark": self.marks}

            def undo_group(self, _name):
                return contextlib.nullcontext()

            def run(self, line):
                self.ran.append(line)
                self.marks += 1

            def scene_info(self):
                return {"items": [{"id": 7, "display_visible": "No"}]}

            def undo(self):
                self.undone += 1
        op = Operandi()
        groups, frames = pe.plan([FINISH, VIEW])
        with self.assertRaises(RuntimeError):
            with pe.Activated(op, groups) as a:
                self.assertEqual(a.switch(frames[0]), {7})
                a.switch(frames[1])
                raise RuntimeError
        self.assertEqual(len(op.ran), 3)        # Red stays active for frame 1
        self.assertEqual(op.undone, 1)

    def test_a_report_says_what_is_missing_first(self):
        lines = pe.report_lines({"size": 3.8e6, "passes": {"names": ["a", "b"], "switches": 3, "keyed": True,
                                                           "unswitched": ["film: no switch"]}})
        self.assertEqual(lines, ["NOT in the passes, film: no switch", "3.8 MB, 2 passes, 3 switches"])
        # Lua writes an empty list as {}
        self.assertEqual(len(pe.report_lines({"size": 1e6, "compact": {"kept": {}}, "passes": {
            "names": ["a"], "switches": 0, "keyed": True, "unswitched": {}}})), 1)


def fbx_arrays(data):
    """{array node: values} of a binary FBX, read by its own structure."""
    out = {}

    def node(at):
        end, count, size, name = struct.unpack_from("<IIIB", data, at)
        if not end:
            return None
        label = data[at + 13:at + 13 + name].decode()
        p = at + 13 + name
        after = p + size
        if count == 1 and data[p:p + 1] in (b"d", b"i"):
            n, packed, length = struct.unpack_from("<III", data, p + 1)
            raw = zlib.decompress(data[p + 13:p + 13 + length])
            out[label] = list(struct.unpack("<%d%s" % (n, data[p:p + 1].decode()), raw))
        while after < end:
            nxt = node(after)
            if nxt is None:
                after += 13
                break
            after = nxt
        assert after == end, label
        return end

    at = 27
    while at is not None:
        at = node(at)
    return out


class FbxTests(unittest.TestCase):
    MESH = {"points": [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0), (0.5, 2, 0)],
            "polygons": [[0, 1, 2, 3], [3, 2, 4]], "tags": ["Body", "Top Lid"],
            "uvs": [(0, 0), (1, 0), (1, 1), (0, 1), (0, 1), (1, 1), (0.5, 0.5)], "normals": [(0, 0, 1)] * 7}

    def test_the_mesh_arrives_whole(self):
        text, _ = objfile.to_obj(self.MESH)
        a = fbx_arrays(fbxfile.to_fbx(fbxfile.read_obj(text.split("\n")), "Mesh"))
        self.assertEqual(a["Vertices"], [float(c) for p in self.MESH["points"] for c in p])
        self.assertEqual(a["PolygonVertexIndex"], [0, 1, 2, ~3, 3, 2, ~4])
        self.assertEqual([(a["UV"][2 * i], a["UV"][2 * i + 1]) for i in a["UVIndex"]], self.MESH["uvs"])
        self.assertEqual(a["Materials"], [0, 1])
        self.assertEqual(a["NormalsIndex"], [0] * 7)

    def test_only_what_it_can_carry_and_what_is_worth_it(self):
        with tempfile.TemporaryDirectory() as root:
            os.mkdir(os.path.join(root, "meshes"))
            big = "".join("v %d 0 0\n" % i for i in range(3000))
            for name, text in (("a", big + "usemtl Body\nf 1 2 3\n"), ("tiny", "v 0 0 0\nf 1 1 1\n"),
                               ("maps", "# qklb-attrs []\n" + big + "f 1 2 3\n")):
                with open(os.path.join(root, "meshes", name + ".obj"), "w") as f:
                    f.write(text)
            rels = ["meshes/%s.obj" % n for n in ("a", "tiny", "maps", "gone")] + ["meshes/b.pts", None]
            self.assertEqual(fbxfile.compact(root, rels), {"meshes/a.obj": "meshes/a.fbx"})
            self.assertEqual(sorted(os.listdir(os.path.join(root, "meshes"))),
                             ["a.fbx", "a.obj", "maps.obj", "tiny.obj"])


if __name__ == "__main__":
    unittest.main()
