"""The whole tool with a real Blender: check, pack, render and estimate on generated scenes.

Skipped when Blender is not found (set BLENDER to point at one).
"""

import hashlib
import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest

from qubera_render import apps
from qubera_render.engines import WORKER_BLENDER

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
GENERATOR = os.path.join(ROOT, "examples", "blender_scene.py")

# Engine ids saved into scenes that are then opened without any add-on.
FOREIGN_ENGINES = {
    "octane": "OctaneRender",
    "ARNOLD": "Arnold",
    "VRAY_RENDER_RT": "V-Ray",
    "PRMAN_RENDER": "RenderMan",
    "RPR": "Radeon ProRender",
    "LUXCORE": "LuxCoreRender",
    "SOME_ENGINE": "SOME_ENGINE",
}

# A scene with one driver that needs Python, an object from another file, and an image sequence,
# which cannot be packed.
MIXED = """
import os, sys, bpy
path = sys.argv[-1]
bpy.context.scene.render.engine = "CYCLES"
driver = bpy.data.objects["Cube"].driver_add("location", 0).driver
driver.type, driver.expression = "SCRIPTED", "len('abc')"
image = bpy.data.images.new("part", 8, 8)
image.file_format = "PNG"
for number in (2, 1):
    image.filepath_raw = os.path.join(os.path.dirname(path), "part_%04d.png" % number)
    image.save()
sequence = bpy.data.images.load(image.filepath_raw)
sequence.source = "SEQUENCE"
sequence.use_fake_user = True
bpy.data.images.remove(image)
other = os.path.join(os.path.dirname(path), "other.blend")
lamp = bpy.data.objects.new("Lamp", bpy.data.lights.new("Lamp", "POINT"))
bpy.data.libraries.write(other, {lamp})
bpy.data.objects.remove(lamp)
with bpy.data.libraries.load(other, link=True) as (found, wanted):
    wanted.objects = ["Lamp"]
bpy.context.scene.collection.objects.link(wanted.objects[0])
bpy.ops.wm.save_as_mainfile(filepath=path)
"""

try:
    BLENDER = apps.find_blender()
except apps.AppError:
    BLENDER = None


def tool(*args):
    env = dict(os.environ, BLENDER=BLENDER, PYTHONPATH=ROOT)
    proc = subprocess.run([sys.executable, "-m", "qubera_render"] + list(args),
                          capture_output=True, text=True, env=env, timeout=600)
    return proc.returncode, proc.stdout, proc.stderr


def png_size(path):
    with open(path, "rb") as f:
        head = f.read(24)
    assert head[:8] == b"\x89PNG\r\n\x1a\n", path
    return struct.unpack(">II", head[16:24])


@unittest.skipIf(BLENDER is None, "Blender not found")
class BlenderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="qubera-render-test-")
        cls.dir = cls.tmp.name

        def make(name, *options):
            path = os.path.join(cls.dir, name)
            subprocess.run(
                [BLENDER, "-b", "--factory-startup", "-noaudio", "--python-exit-code", "3",
                 "--python", GENERATOR, "--", path] + list(options),
                check=True, capture_output=True, timeout=300)
            return path

        cls.ring = make("ring.blend")
        cls.mixed = os.path.join(cls.dir, "mixed.blend")
        subprocess.run([BLENDER, "-b", "--factory-startup", "-noaudio", "--python-exit-code", "3",
                        "--python-expr", MIXED, "--", cls.mixed],
                       check=True, capture_output=True, timeout=300)
        cls.missing = make("missing.blend", "--missing")
        cls.eevee = make("eevee.blend", "--engine", "eevee")
        cls.foreign = {engine: make("%s.blend" % engine, "--engine", engine)
                       for engine in FOREIGN_ENGINES}

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def check(self, path):
        """The verdict on a scene. A Blender newer than the worker's saves scenes that the worker
        cannot open; that problem is checked here, and left out of the result."""
        code, out, err = tool("check", "--json", path)
        self.assertIn(code, (0, 1), err)
        info = json.loads(out)
        review = info["review"]
        self.assertEqual(code, 0 if review["ready"] else 1)
        newer = tuple(map(int, info["saved_with"].split("."))) > WORKER_BLENDER
        about_the_worker = [p for p in review["problems"] if "the Qubera worker has" in p]
        self.assertEqual(len(about_the_worker), 1 if newer else 0)
        review["problems"] = [p for p in review["problems"] if p not in about_the_worker]
        return 1 if review["problems"] else 0, review

    def test_ready_scene(self):
        code, review = self.check(self.ring)
        self.assertEqual(code, 0)
        self.assertEqual(review["engine"]["id"], "CYCLES")

    def test_driver_library_and_sequence(self):
        code, review = self.check(self.mixed)
        self.assertEqual(code, 0)
        self.assertEqual(review["notes"], [
            "1 driver uses a Python expression; scripts in a scene do not run here"])
        code, stdout, err = tool("pack", self.mixed, "--out", os.path.join(self.dir, "mixed"))
        self.assertEqual(code, 1, err)
        self.assertEqual([line.strip() for line in stdout.splitlines()[1:]],
                         ["not packed (image, found): part_0001.png"])
        os.rename(os.path.join(self.dir, "other.blend"), os.path.join(self.dir, "moved.blend"))
        code, review = self.check(os.path.join(self.dir, "mixed", "mixed.blend"))
        self.assertEqual((code, review["problems"]), (0, []))

    def test_engines_without_their_add_ons(self):
        for engine, path in self.foreign.items():
            with self.subTest(engine=engine):
                code, review = self.check(path)
                self.assertEqual(code, 1)
                self.assertEqual(review["engine"]["id"], engine)
                self.assertEqual(review["engine"]["name"], FOREIGN_ENGINES[engine])
                self.assertFalse(review["engine"]["renders"])

    def test_eevee_is_not_rendered_yet(self):
        code, review = self.check(self.eevee)
        self.assertEqual(code, 1)
        self.assertEqual(review["engine"]["name"], "EEVEE")

    def test_missing_file(self):
        code, review = self.check(self.missing)
        self.assertEqual(code, 1)
        self.assertIn("1 file missing", review["problems"])

    def test_pack(self):
        out = os.path.join(self.dir, "packed")
        code, stdout, err = tool("pack", "--json", self.missing, "--out", out)
        self.assertEqual(code, 1, err)
        result = json.loads(stdout)
        self.assertTrue(os.path.isfile(result["scene_file"]))
        self.assertEqual([os.path.basename(f["path"]) for f in result["packed_now"]],
                         ["checker.png"])
        self.assertEqual([os.path.basename(f["path"]) for f in result["not_packed"]],
                         ["missing.png"])
        code, review = self.check(result["scene_file"])
        self.assertEqual(review["problems"], ["1 file missing"])

    def test_render(self):
        out = os.path.join(self.dir, "frames")
        code, stdout, err = tool("render", self.ring, "--out", out, "--frames", "1,12",
                                 "--resolution", "64x36", "--samples", "4",
                                 "--device", "cpu", "--threads", "2")
        self.assertEqual(code, 0, err + stdout)
        with open(os.path.join(out, "manifest.json")) as f:
            manifest = json.load(f)
        self.assertEqual([f["frame"] for f in manifest["frames"]], [1, 12])
        self.assertEqual(manifest["device"]["type"], "CPU")
        for frame in manifest["frames"]:
            path = os.path.join(out, frame["file"])
            self.assertEqual(png_size(path), (64, 36))
            with open(path, "rb") as f:
                self.assertEqual(hashlib.sha256(f.read()).hexdigest(), frame["sha256"])

    def test_the_same_frame_twice(self):
        files = []
        for out in ("once", "twice"):
            out = os.path.join(self.dir, out)
            code, _, err = tool("render", self.ring, "--out", out, "--frames", "3", "--resolution",
                                "64x36", "--samples", "4", "--device", "cpu")
            self.assertEqual(code, 0, err)
            with open(os.path.join(out, "frame_0003.png"), "rb") as f:
                files.append(f.read())
        self.assertEqual(files[0], files[1])
        for text in (b"tEXt", b"ring.blend"):
            self.assertNotIn(text, files[0])

    def test_check_goes_on_after_a_bad_file(self):
        bad = os.path.join(self.dir, "bad.blend")
        with open(bad, "wb") as f:
            f.write(b"not a scene")
        code, stdout, err = tool("check", "--json", bad, self.ring)
        self.assertEqual(code, 2)
        self.assertIn("bad.blend: ", err)
        self.assertEqual([json.loads(line)["review"]["engine"]["id"] for line in
                          stdout.splitlines()], ["CYCLES"])

    def test_render_into_a_folder_that_cannot_be_made(self):
        code, _, err = tool("render", self.ring, "--out", os.path.join(self.ring, "frames"))
        self.assertEqual(code, 2)
        self.assertIn("cannot make the folder", err)
        self.assertNotIn("Traceback", err)

    def test_render_refuses_other_engines(self):
        code, _, err = tool("render", self.foreign["octane"], "--out",
                            os.path.join(self.dir, "never"))
        self.assertEqual(code, 2)
        self.assertIn("not ready", err)

    def test_estimate(self):
        settings = ["--resolution", "160x90", "--samples", "16", "--device", "cpu",
                    "--threads", "2"]
        code, stdout, err = tool("estimate", "--json", self.ring, "--price-per-hour", "1.5",
                                 *settings)
        self.assertEqual(code, 0, err)
        result = json.loads(stdout)
        self.assertEqual((result["frames"], result["test_frames"]), (24, 3))
        self.assertIn("cost", result)

        # A loose bound: other work on the machine moves both numbers.
        code, stdout, err = tool("render", "--json", self.ring, "--out",
                                 os.path.join(self.dir, "all"), *settings)
        self.assertEqual(code, 0, err)
        actual = json.loads(stdout)["total_seconds"]
        self.assertTrue(actual / 4 < result["total_seconds"] < actual * 4,
                        "estimate %.1fs, render %.1fs" % (result["total_seconds"], actual))


if __name__ == "__main__":
    unittest.main()
