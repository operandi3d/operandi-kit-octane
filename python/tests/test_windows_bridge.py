# SPDX-License-Identifier: MIT
"""Windows: the bridge folder the Octane scripts pick matches the kit's,
and the Octane Program is kept between sessions (issue #41)."""
import os
import re
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from octane_bridge import octane_app  # noqa: E402

OCTANE = os.path.join(os.path.dirname(__file__), "..", "..", "octane")
SCRIPTS = ("OperandiLiveBridge_service.lua", "OperandiLiveBridge_start.lua", "OperandiBatch.lua")
FN = re.compile(r"local function operandiBridgeDir\(\).*?\nend\n", re.S)


def bridge_fn(name):
    with open(os.path.join(OCTANE, name), encoding="utf-8") as f:
        m = FN.search(f.read())
    return m.group(0) if m else None


class ProgramKept(unittest.TestCase):
    def test_round_trip(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual(octane_app.saved_program(root), "")
            octane_app.save_program(root, r"C:\Program Files\OTOY\Octane\octane.exe")
            self.assertEqual(octane_app.saved_program(root), r"C:\Program Files\OTOY\Octane\octane.exe")
            octane_app.save_program(root, "")
            self.assertEqual(octane_app.saved_program(root), "")


class BridgeFolder(unittest.TestCase):
    def test_every_script_picks_it_the_same_way(self):
        fns = [bridge_fn(n) for n in SCRIPTS]
        self.assertTrue(all(fns), "operandiBridgeDir missing in a script")
        self.assertEqual(len(set(fns)), 1)

    def test_lua_matches_the_kit(self):
        try:
            import lupa
        except ImportError:
            self.skipTest("lupa not installed")
        fn = bridge_fn(SCRIPTS[0])
        cases = [
            ("/Users/x/Library/Caches/OctaneRender", {}, "/Users/x/Library/Caches/OctaneRender/OperandiLiveBridge"),
            ("C:\\Users\\x\\AppData\\Local\\Temp", {"LOCALAPPDATA": "C:\\Users\\x\\AppData\\Local"},
             "C:\\Users\\x\\AppData\\Local/OctaneRender/OperandiLiveBridge"),
            ("C:\\T", {"LOCALAPPDATA": "C:\\L", "OPERANDI_OCTANE_DIR": "D:\\bridge"}, "D:\\bridge"),
        ]
        for temp, env, want in cases:
            lua = lupa.LuaRuntime()
            g = lua.globals()
            g.TEMP = temp
            g.ENV = lua.table_from(env)
            lua.execute("octane = {file = {getSpecialDirectories = function() return {tempDirectory = TEMP} end}}"
                        "; os.getenv = function(k) return ENV[k] end")
            self.assertEqual(lua.execute(fn + "\nreturn operandiBridgeDir()"), want)



class ViewFilesStayInCache(unittest.TestCase):
    def test_override_keeps_ui_under_cache(self):
        from octane_bridge import exchange, viewtools
        old = os.environ.get("OPERANDI_OCTANE_DIR")
        with tempfile.TemporaryDirectory() as moved:
            os.environ["OPERANDI_OCTANE_DIR"] = moved
            try:
                self.assertEqual(viewtools.ui_dir(moved), os.path.join(exchange.cache_dir(), "ui"))
                other = os.path.join(moved, "x")
                self.assertEqual(viewtools.ui_dir(other), os.path.join(other, "ui"))
            finally:
                if old is None:
                    del os.environ["OPERANDI_OCTANE_DIR"]
                else:
                    os.environ["OPERANDI_OCTANE_DIR"] = old


if __name__ == "__main__":
    unittest.main()
