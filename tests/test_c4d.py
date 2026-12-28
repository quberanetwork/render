"""Check and pack with a real Cinema 4D (c4dpy), on generated scenes.

Skipped when c4dpy is not found (set C4DPY to point at one). Cinema 4D needs a license.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest

from qubera_render import apps

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
GENERATOR = os.path.join(ROOT, "tests", "c4d_scene.py")
UNKNOWN_ENGINE = 1999999

try:
    C4DPY = apps.find_c4dpy()
except apps.AppError:
    C4DPY = None


def tool(*args):
    env = dict(os.environ, C4DPY=C4DPY, PYTHONPATH=ROOT)
    proc = subprocess.run([sys.executable, "-m", "qubera_render"] + list(args),
                          capture_output=True, text=True, env=env, timeout=600)
    return proc.returncode, proc.stdout, proc.stderr


@unittest.skipIf(C4DPY is None, "c4dpy not found")
class Cinema4DTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="qubera-render-c4d-")
        cls.dir = cls.tmp.name

        def make(name, *options):
            path = os.path.join(cls.dir, name)
            subprocess.run([C4DPY, GENERATOR, path] + list(options),
                           check=True, capture_output=True, timeout=300)
            return path

        cls.standard = make("standard.c4d", "--engine", "standard")
        cls.redshift = make("redshift.c4d", "--engine", "redshift", "--missing")
        cls.octane = make("octane.c4d", "--engine", "1029525")
        cls.unknown = make("unknown.c4d", "--engine", str(UNKNOWN_ENGINE))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def check(self, path):
        code, out, err = tool("check", "--json", path)
        self.assertIn(code, (0, 1), err)
        return json.loads(out)

    def test_engines(self):
        cases = [(self.standard, "Cinema 4D Standard"), (self.redshift, "Redshift"),
                 (self.octane, "OctaneRender"), (self.unknown, str(UNKNOWN_ENGINE))]
        for path, name in cases:
            with self.subTest(engine=name):
                review = self.check(path)["review"]
                self.assertEqual(review["engine"]["name"], name)
                self.assertFalse(review["ready"])

    def test_files(self):
        info = self.check(self.redshift)
        names = sorted((os.path.basename(f["path"]), f["exists"]) for f in info["files"])
        self.assertEqual(names, [("checker.png", True), ("missing.png", False)])

    def test_pack(self):
        out = os.path.join(self.dir, "packed")
        code, stdout, err = tool("pack", "--json", self.redshift, "--out", out)
        self.assertEqual(code, 1, err)
        result = json.loads(stdout)
        self.assertEqual(os.path.basename(result["scene_file"]), "redshift.c4d")
        self.assertEqual([os.path.basename(p) for p in result["copied"]], ["checker.png"])
        self.assertEqual([os.path.basename(p) for p in result["missing"]], ["missing.png"])
        self.assertTrue(os.path.isfile(os.path.join(out, "tex", "checker.png")))
        code, _, err = tool("pack", self.redshift, "--out", out)
        self.assertEqual(code, 2)
        self.assertIn("is not empty, so choose another folder", err)
        self.assertTrue(os.path.isfile(result["scene_file"]))


if __name__ == "__main__":
    unittest.main()
