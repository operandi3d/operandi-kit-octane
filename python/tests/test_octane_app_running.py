# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from octane_bridge import octane_app  # noqa: E402

APP = "/Applications/Octane X.app/Contents/MacOS/octane"


class RunningTest(unittest.TestCase):
    def test_an_octane_that_is_closing_does_not_count(self):
        self.assertTrue(octane_app._alive_octane("Ss   " + APP))
        self.assertFalse(octane_app._alive_octane("E    " + APP), "exiting (macOS)")
        self.assertFalse(octane_app._alive_octane("Z    " + APP), "a zombie")
        self.assertFalse(octane_app._alive_octane("S    " + APP + " -s " + octane_app.BATCH_SCRIPT))
        self.assertFalse(octane_app._alive_octane("S    /usr/bin/python3"))
        self.assertFalse(octane_app._alive_octane("S    grep MacOS/octane --script"), "a grep")
        self.assertFalse(octane_app._alive_octane("S    /usr/bin/vim " + APP), "an editor")
        self.assertTrue(octane_app._alive_octane("S    /opt/OctaneRender/octane --script x.lua"))


if __name__ == "__main__":
    unittest.main()
