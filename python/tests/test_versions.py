# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from octane_bridge import versions, viewtools  # noqa: E402


class VersionTest(unittest.TestCase):
    def test_the_kit_knows_its_own_script(self):
        self.assertRegex(versions.shipped_service() or "", r"^\d+\.\d+\.\d+$")

    def test_an_old_octane_or_script_gets_a_note(self):
        new = {"version": "0.8.37", "stats": {"octane": "2027.1 Beta 1"}}
        self.assertIsNone(versions.problem(new, "0.8.37"))
        self.assertIsNone(versions.problem({}, "0.8.37"))            # not known yet
        self.assertIn("2027.1 or newer", versions.problem({"stats": {"octane": "2026.1.2"}}, "0.8.37"))
        old = versions.problem(dict(new, version="0.8.9"), "0.8.37")
        self.assertIn("OperandiLiveBridge_start", old)               # 0.8.9 < 0.8.37, not text order
        self.assertIsNone(versions.problem(dict(new, version="0.8.40"), "0.8.37"))

    def test_the_status_line_carries_it(self):
        line = viewtools.status_line({"stats": {"octane": "2026.1"}})
        self.assertIn("newer", line["warning"])
        self.assertNotIn("warning", viewtools.status_line({"stats": {"octane": "2027.2"}}))


if __name__ == "__main__":
    unittest.main()
