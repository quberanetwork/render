"""The whole tool with a real Blender, on scenes that these tests make themselves.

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
from qubera_render.engines import QUBERA_BLENDER

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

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
                          capture_output=True, encoding="utf-8", env=env, timeout=600)
    return proc.returncode, proc.stdout, proc.stderr


def png_size(path):
    with open(path, "rb") as f:
        head = f.read(24)
    assert head[:8] == b"\x89PNG\r\n\x1a\n", path
    return struct.unpack(">II", head[16:24])


def box(data, *path):
    """The contents of a box in an MP4 file, by the names of the boxes around it."""
    for name in path:
        place = 0
        while data[place + 4:place + 8] != name:
            place += struct.unpack(">I", data[place:place + 4])[0]
        data = data[place + 8:place + struct.unpack(">I", data[place:place + 4])[0]]
    return data


def film_facts(path):
    """Width, height, seconds and codec of an MP4 file."""
    with open(path, "rb") as f:
        data = f.read()
    about, track = box(data, b"moov", b"mvhd"), box(data, b"moov", b"trak", b"tkhd")
    scale, length = struct.unpack(">II", about[12:20])
    width, height = struct.unpack(">II", track[-8:])
    kind = box(data, b"moov", b"trak", b"mdia", b"minf", b"stbl", b"stsd")[12:16]
    return width >> 16, height >> 16, length / scale, kind


@unittest.skipIf(BLENDER is None, "Blender not found")
class BlenderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="qubera-render-test-")
        cls.dir = cls.tmp.name

        def make(name, *options):
            path = os.path.join(cls.dir, name)
            code, _, err = tool("example", path, *options)
            assert code == 0, err
            return path

        cls.teapot = make("teapot.blend")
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
        code, out, err = tool("check", "--json", path)
        self.assertIn(code, (0, 1), err)
        info = json.loads(out)
        review = info["review"]
        self.assertEqual(code, 0 if review["ready"] else 1)
        # Qubera has a note for every scene from a Blender that is newer than its own.
        newer = tuple(map(int, info["saved_with"].split("."))) > QUBERA_BLENDER
        about_qubera = [note for note in review["notes"] if "Qubera renders with" in note]
        self.assertEqual(len(about_qubera), 1 if newer else 0)
        self.assertEqual(review["ready_for_qubera"], review["ready"] and not newer)
        review["notes"] = [note for note in review["notes"] if note not in about_qubera]
        return code, review

    def test_ready_scene(self):
        code, review = self.check(self.teapot)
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

    def test_eevee(self):
        code, review = self.check(self.eevee)
        self.assertEqual(code, 1)
        self.assertEqual(review["problems"],
                         ["the scene uses EEVEE, so choose Cycles in Render Properties"])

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
                         ["dots.png"])
        self.assertEqual([os.path.basename(f["path"]) for f in result["not_packed"]],
                         ["missing.png"])
        code, review = self.check(result["scene_file"])
        self.assertEqual(review["problems"], ["1 file missing"])

    def film(self, folder, *options):
        """Render the teapot into FOLDER, small and quick. Returns the manifest and the output."""
        out = os.path.join(self.dir, folder)
        code, stdout, err = tool("film", self.teapot, "--out", out, "--resolution", "64x36",
                                 "--samples", "4", "--device", "cpu", *options)
        self.assertEqual(code, 0, err + stdout)
        with open(os.path.join(out, "manifest.json")) as f:
            return out, json.load(f), stdout

    def test_film(self):
        out, manifest, stdout = self.film("film", "--frames", "1-5,12", "--threads", "2")
        self.assertEqual([f["frame"] for f in manifest["frames"]], [1, 2, 3, 4, 5, 12])
        self.assertEqual(manifest["device"]["type"], "CPU")
        for made in manifest["frames"] + [manifest["film"]]:
            with open(os.path.join(out, made["file"]), "rb") as f:
                data = f.read()
            self.assertEqual((len(data), hashlib.sha256(data).hexdigest()),
                             (made["bytes"], made["sha256"]))
        self.assertEqual(png_size(os.path.join(out, "frame_0012.png")), (64, 36))
        self.assertEqual(film_facts(os.path.join(out, "film.mp4")), (64, 36, 6 / 24, b"avc1"))
        self.assertIn("film.mp4", stdout.splitlines()[-1])

    def test_film_with_odd_sides(self):
        out, manifest, _ = self.film("odd", "--frames", "1-2", "--resolution", "65x37")
        self.assertEqual(manifest["resolution"], [65, 37])
        self.assertEqual(film_facts(os.path.join(out, "film.mp4"))[:2], (64, 36))

    def test_one_picture(self):
        out, manifest, stdout = self.film("picture", "--frames", "7")
        self.assertEqual(sorted(os.listdir(out)), ["frame_0007.png", "manifest.json"])
        self.assertNotIn("film", manifest)
        self.assertIn("frame_0007.png", stdout.splitlines()[-1])

    def test_exr(self):
        out, _, _ = self.film("exr", "--frames", "1-2", "--format", "exr")
        self.assertEqual(sorted(os.listdir(out)),
                         ["frame_0001.exr", "frame_0002.exr", "manifest.json"])

    def test_go_on_where_it_stopped(self):
        out, first, _ = self.film("stopped", "--frames", "1-3")
        os.remove(os.path.join(out, "frame_0002.png"))
        with open(os.path.join(out, "frame_0003.png"), "ab") as f:
            f.write(b"changed")
        os.utime(os.path.join(out, "frame_0001.png"), (1, 1))
        _, second, stdout = self.film("stopped", "--frames", "1-4")
        self.assertIn("1 frame from the last time", stdout)
        self.assertEqual(os.stat(os.path.join(out, "frame_0001.png")).st_mtime, 1)
        self.assertEqual([f["frame"] for f in second["frames"]], [1, 2, 3, 4])
        self.assertEqual([f["sha256"] for f in first["frames"]],
                         [f["sha256"] for f in second["frames"][:3]])
        _, _, stdout = self.film("stopped", "--frames", "1-4", "--samples", "5")
        self.assertNotIn("from the last time", stdout)

    def test_the_same_frame_twice(self):
        files = []
        for folder in ("once", "twice"):
            out, _, _ = self.film(folder, "--frames", "3")
            with open(os.path.join(out, "frame_0003.png"), "rb") as f:
                files.append(f.read())
        self.assertEqual(files[0], files[1])
        for text in (b"tEXt", b"teapot.blend"):
            self.assertNotIn(text, files[0])

    def test_example_needs_a_name_for_blender(self):
        code, _, err = tool("example", os.path.join(self.dir, "teapot.txt"))
        self.assertEqual(code, 2)
        self.assertIn("only .blend", err)

    def test_check_goes_on_after_a_bad_file(self):
        bad = os.path.join(self.dir, "bad.blend")
        with open(bad, "wb") as f:
            f.write(b"not a scene")
        code, stdout, err = tool("check", "--json", bad, self.teapot)
        self.assertEqual(code, 2)
        self.assertIn("bad.blend: ", err)
        self.assertEqual([json.loads(line)["review"]["engine"]["id"] for line in
                          stdout.splitlines()], ["CYCLES"])

    def test_render_into_a_folder_that_cannot_be_made(self):
        code, _, err = tool("film", self.teapot, "--out", os.path.join(self.teapot, "frames"))
        self.assertEqual(code, 2)
        self.assertIn("cannot make the folder", err)
        self.assertNotIn("Traceback", err)

    def test_render_refuses_other_engines(self):
        code, _, err = tool("film", self.foreign["octane"], "--out",
                            os.path.join(self.dir, "never"))
        self.assertEqual(code, 2)
        self.assertIn("not ready", err)

    def test_estimate(self):
        settings = ["--resolution", "160x90", "--samples", "16", "--device", "cpu",
                    "--threads", "2"]
        code, stdout, err = tool("estimate", "--json", self.teapot, "--price-per-hour", "1.5",
                                 *settings)
        self.assertEqual(code, 0, err)
        result = json.loads(stdout)
        self.assertEqual((result["frames"], result["test_frames"]), (24, 3))
        self.assertIn("cost", result)

        # A loose bound: other work on the machine moves both numbers.
        code, stdout, err = tool("film", "--json", self.teapot, "--out",
                                 os.path.join(self.dir, "all"), *settings)
        self.assertEqual(code, 0, err)
        actual = json.loads(stdout)["total_seconds"]
        self.assertTrue(actual / 4 < result["total_seconds"] < actual * 4,
                        "estimate %.1fs, film %.1fs" % (result["total_seconds"], actual))


if __name__ == "__main__":
    unittest.main()
