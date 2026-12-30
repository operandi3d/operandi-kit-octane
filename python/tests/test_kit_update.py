# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""The kit updated while Operandi runs, and a new session after an old one."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
import unittest.mock

PYTHON = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, PYTHON)

from octane_bridge.exchange import cache_dir  # noqa: E402

# In a process of its own: it replaces the modules the other tests hold.
HOST = textwrap.dedent("""
    import importlib, os, shutil, sys, types
    new, kit_dir = sys.argv[1:]
    sys.dont_write_bytecode = True
    op = types.ModuleType("operandi")
    op.tag = lambda item, key: ""
    op.set_tag = lambda *a: None
    op.scene_snapshot = lambda *a, **k: {"camera": {"id": 3}, "time": {"fps": 24.0}}
    op.every = lambda *a, **k: types.SimpleNamespace(stop=lambda: None)
    sys.modules["operandi"] = op
    sys.path.insert(0, kit_dir)
    kit = importlib.import_module("octane_bridge")
    assert not hasattr(kit.compositor.Store, "text")
    shutil.rmtree(kit_dir)
    shutil.copytree(new, kit_dir)
    importlib.invalidate_caches()
    kit = importlib.reload(kit)     # as Operandi's _kit_start does
    kit.start(types.SimpleNamespace(id="octane_bridge"))
    kit._load_comps()
    assert hasattr(kit.compositor.Store, "text")
    assert kit.viewtools is sys.modules["octane_bridge.viewtools"]
""")


class KitUpdateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        # the views' files stay in the cache folder whatever the bridge folder
        self.env = dict(os.environ, HOME=self.tmp.name, USERPROFILE=self.tmp.name,
                        XDG_CACHE_HOME=self.tmp.name, LOCALAPPDATA=self.tmp.name)
        for name in ("OPERANDI_OCTANE_DIR", "QKLB_DIR"):
            self.env.pop(name, None)
        with unittest.mock.patch.dict(os.environ, self.env):
            self.root = cache_dir()
        self.ui = os.path.join(self.root, "ui")
        os.makedirs(self.ui)

    def tearDown(self):
        self.tmp.cleanup()

    def left_by_the_last_session(self):
        with open(os.path.join(self.ui, "frame.bmp"), "wb") as f:
            f.write(b"BM the last scene")
        with open(os.path.join(self.ui, "frame.src"), "w") as f:
            f.write("frame frame.bmp 1.0 17")
        with open(os.path.join(self.ui, "view.json"), "w") as f:
            json.dump({"live": True, "meshes": 2, "line": {"meshes": 2}}, f)
        with open(os.path.join(self.ui, "passes.json"), "w") as f:
            json.dump({"items": [{"label": "Old", "value": "Old"}], "current": "Old"}, f)

    def assert_idle(self):
        with open(os.path.join(self.ui, "frame.bmp"), "rb") as f:
            self.assertNotIn(b"the last scene", f.read())
        with open(os.path.join(self.ui, "view.json")) as f:
            view = json.load(f)
        self.assertFalse(view["live"])
        self.assertNotIn("meshes", view["line"])
        with open(os.path.join(self.ui, "passes.json")) as f:
            self.assertEqual(json.load(f)["current"], "Beauty")

    def run_host(self, code, *args):
        done = subprocess.run([sys.executable, "-c", code, *args], env=self.env,
                              capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_an_update_while_operandi_runs_replaces_every_module(self):
        self.left_by_the_last_session()
        old = os.path.join(self.tmp.name, "kit")
        shutil.copytree(PYTHON, old, ignore=shutil.ignore_patterns("tests", "__pycache__"))
        path = os.path.join(old, "octane_bridge", "compositor.py")
        with open(path) as f:
            text = f.read()
        with open(path, "w") as f:      # the older kit's Store
            f.write(text.replace("def text(", "def _text_before(", 1))
        self.run_host(HOST, PYTHON, old)
        self.assert_idle()

    def test_a_new_session_shows_nothing_of_the_last_one(self):
        self.left_by_the_last_session()
        code = HOST.replace('assert not hasattr(kit.compositor.Store, "text")\n', "")
        kit = os.path.join(self.tmp.name, "kit")
        shutil.copytree(PYTHON, kit, ignore=shutil.ignore_patterns("tests", "__pycache__"))
        self.run_host(code.replace("kit = importlib.reload(kit)", "pass"), PYTHON, kit)
        self.assert_idle()


if __name__ == "__main__":
    unittest.main()
