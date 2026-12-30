# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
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



class HeadlessQuitsWithOperandi(unittest.TestCase):
    """A headless Octane quits once Operandi stops beating (funk, Windows:
    Octane stayed in the Task Manager after Operandi closed)."""

    def run_loop(self, root, beats=None, jump_at=None, limit=4000):
        try:
            import lupa
        except ImportError:
            self.skipTest("lupa not installed")
        with open(os.path.join(OCTANE, SCRIPTS[1]), encoding="utf-8") as f:
            src = f.read()
        loop = src[src.index("if headless then"):src.index("return 0", src.index("if headless then"))]
        lua = lupa.LuaRuntime()
        g = lua.globals()
        g.ROOT = root
        g.LIMIT = limit
        g.JUMP = jump_at or -1
        g.BEAT = beats if beats is not None else -1
        lua.execute("""
            CLOCK, CALLS = 1000000, 0
            os.time = function() return CLOCK end
            octane = {gui = {dispatchGuiEvents = function()
              CALLS = CALLS + 1
              if CALLS > LIMIT then error("still running") end
              CLOCK = CLOCK + 1
              if CALLS == JUMP then CLOCK = CLOCK + 3600 end
              if BEAT > 0 and CLOCK % BEAT == 0 then
                local f = io.open(ROOT .. "/host", "w"); f:write(tostring(CLOCK)); f:close()
              end
            end}}
            function operandiBridgeDir() return ROOT end
            headless = true
        """)
        try:
            lua.execute(loop)
        except lupa.LuaError as e:
            if "still running" in str(e):
                return None
            raise
        return g.CALLS

    def write_host(self, root, t):
        with open(os.path.join(root, octane_app.HOST_FILE), "w") as f:
            f.write(str(t))

    def test_quits_once_operandi_is_gone(self):
        with tempfile.TemporaryDirectory() as root:
            self.write_host(root, 1000000)
            calls = self.run_loop(root)
            self.assertIsNotNone(calls)
            self.assertLess(calls, 80)

    def test_stays_while_operandi_beats(self):
        with tempfile.TemporaryDirectory() as root:
            self.write_host(root, 1000000)
            self.assertIsNone(self.run_loop(root, beats=10, limit=600))

    def test_stays_without_a_beat_file(self):
        # an older kit never writes one
        with tempfile.TemporaryDirectory() as root:
            self.assertIsNone(self.run_loop(root, limit=600))

    def test_waking_from_sleep_gives_the_kit_time(self):
        with tempfile.TemporaryDirectory() as root:
            self.write_host(root, 1000000)
            # the beat resumes 20 s after waking, before the grace runs out
            self.assertIsNone(self.run_loop(root, beats=10, jump_at=30, limit=600))

    def test_the_kit_writes_the_beat(self):
        with tempfile.TemporaryDirectory() as root:
            octane_app.beat_host(root)
            with open(os.path.join(root, octane_app.HOST_FILE)) as f:
                self.assertTrue(f.read().isdigit())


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
