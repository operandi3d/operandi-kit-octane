# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""What a release holds for Operandi's Check for Updates (package.sh --release)."""
import hashlib
import os
import shutil
import subprocess
import tempfile
import tomllib
import unittest
import zipfile

KIT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


@unittest.skipUnless(shutil.which("sh") and shutil.which("zip"), "needs sh and zip")
class ReleasePackageTests(unittest.TestCase):
    def test_a_release_has_a_package_per_platform_and_their_checksums(self):
        with open(os.path.join(KIT, "kit.toml"), "rb") as f:
            kit = tomllib.load(f)["kit"]
        self.assertEqual(kit["update_repo"], "operandi3d/operandi-kit-octane")
        with tempfile.TemporaryDirectory() as out:
            subprocess.run(["sh", os.path.join(KIT, "package.sh"), "--release", out], check=True,
                           stdout=subprocess.DEVNULL)
            name = "%s-%s" % (kit["id"], kit["version"])
            wanted = {name + ".opkit"} | {"%s-%s.opkit" % (name, p) for p in (
                "macos-aarch64", "macos-x86_64", "windows-x86_64", "linux-x86_64")}
            with open(os.path.join(out, "SHA256SUMS.txt")) as f:
                sums = {line.split()[1]: line.split()[0] for line in f}
            self.assertEqual(set(sums), wanted)
            self.assertEqual(set(os.listdir(out)), wanted | {"SHA256SUMS.txt"})
            for file, digest in sums.items():
                with open(os.path.join(out, file), "rb") as f:
                    self.assertEqual(hashlib.sha256(f.read()).hexdigest(), digest)
            with zipfile.ZipFile(os.path.join(out, name + "-windows-x86_64.opkit")) as z:
                self.assertIn("kit.toml", z.namelist())


if __name__ == "__main__":
    unittest.main()
