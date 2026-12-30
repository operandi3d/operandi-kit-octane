# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
import copy
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from octane_bridge.live import ScatterRows  # noqa: E402
from tests.test_bridge import IDENT, QUAD, moved, snapshot  # noqa: E402


class Scene:
    """An Operandi with scatter revisions and matrices= (or without)."""

    def __init__(self, revisions=True):
        self.revisions = revisions
        self.rows = {"5|1": [moved(1), moved(2)]}
        self.asked = []

    def snapshot(self, matrices=None):
        if matrices is not None and not self.revisions:
            raise TypeError("matrices")
        self.asked.append(matrices)
        s = snapshot([dict(QUAD, id=1, world=IDENT, visible=False, revision="p")])
        s["scatters"] = []
        for sid, rows in self.rows.items():
            sc = {"id": sid, "source": 1}
            if self.revisions:
                sc.update(count=len(rows), revision="r%d" % len(rows))
            if matrices is None or matrices == "all" or (matrices != "none" and sid in matrices):
                sc["matrices"] = copy.deepcopy(rows)
            s["scatters"].append(sc)
        return s


class ScatterRowsTest(unittest.TestCase):
    def test_rows_are_asked_for_only_when_a_revision_changed(self):
        scene, rows = Scene(), ScatterRows()
        self.assertEqual(len(rows.read(scene)["scatters"][0]["matrices"]), 2)
        self.assertTrue(rows.supported)
        snap = rows.read(scene)                    # still: no rows sent at all
        self.assertEqual(scene.asked[-1], "none")
        self.assertEqual(len(snap["scatters"][0]["matrices"]), 2)
        scene.rows["5|1"].append(moved(3))         # the sim moved on
        snap = rows.read(scene)
        self.assertEqual(scene.asked[-2:], ["none", ["5|1"]])
        self.assertEqual(len(snap["scatters"][0]["matrices"]), 3)
        del scene.rows["5|1"]
        rows.read(scene)
        self.assertEqual(rows.rows, {})

    def test_an_older_operandi_sends_all_rows(self):
        scene, rows = Scene(revisions=False), ScatterRows()
        rows.read(scene)
        rows.read(scene)
        self.assertFalse(rows.supported)
        self.assertEqual(scene.asked, [None, None])

    def test_sync_skips_scatters_whose_revisions_are_as_sent(self):
        import tempfile
        from octane_bridge import Exchange, Sync
        sync = Sync(Exchange(tempfile.mkdtemp()))
        scene, rows = Scene(), ScatterRows()
        first = sync.collect(rows.read(scene))
        self.assertTrue(any(o["op"] == "scatters" for o in first))
        self.assertFalse(any(o["op"] == "scatters" for o in sync.collect(rows.read(scene))))
        scene.rows["5|1"].append(moved(4))
        again = [o for o in sync.collect(rows.read(scene)) if o["op"] == "scatters"]
        self.assertEqual(len(again[0]["items"][0]["matrices"]), 3)


if __name__ == "__main__":
    unittest.main()
