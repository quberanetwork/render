# SPDX-FileCopyrightText: 2026 Qubera
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The whole tool with a real Blender, on scenes that these tests make themselves.

Skipped when Blender is not found (set BLENDER to point at one).
"""

import hashlib
import json
import os
import re
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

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

# A scene with one driver that needs Python, objects from two other files, and files that cannot
# be packed: an image sequence, a volume, a lamp profile, and the bark of a tree in the other file.
MIXED = """
import os, sys, bpy
path = sys.argv[-1]
place = lambda name: os.path.join(os.path.dirname(path), name)
bpy.context.scene.render.engine = "CYCLES"
driver = bpy.data.objects["Cube"].driver_add("location", 0).driver
driver.type, driver.expression = "SCRIPTED", "len('abc')"
image = bpy.data.images.new("part", 8, 8)
image.file_format = "PNG"
for name in ("bark.png", "part_0002.png", "part_0001.png"):
    image.filepath_raw = place(name)
    image.save()
sequence = bpy.data.images.load(image.filepath_raw)
sequence.source = "SEQUENCE"
sequence.use_fake_user = True
bpy.data.images.remove(image)
for name in ("smoke.vdb", "lamp.ies", "notes.txt"):
    with open(place(name), "w") as f:
        f.write(name)
bpy.data.texts.load(place("notes.txt"))
smoke = bpy.data.volumes.new("Smoke")
smoke.filepath, smoke.use_fake_user = place("smoke.vdb"), True
light = bpy.data.lights["Light"]
light.use_nodes = True
profile = light.node_tree.nodes.new("ShaderNodeTexIES")
profile.mode, profile.filepath = "EXTERNAL", place("lamp.ies")
lamp = bpy.data.objects.new("Lamp", bpy.data.lights.new("Lamp", "POINT"))
bark = bpy.data.materials.new("Bark")
bark.node_tree.nodes.new("ShaderNodeTexImage").image = bpy.data.images.load(place("bark.png"))
tree = bpy.data.objects.new("Tree", bpy.data.meshes.new("Tree"))
tree.data.materials.append(bark)
bpy.data.libraries.write(place("other.blend"), {tree})
bpy.data.libraries.write(place("kept.blend"), {lamp})
bpy.data.batch_remove([lamp, tree, bark, bpy.data.images["bark.png"]])
for name, wish, options in (("other.blend", "Tree", {}), ("kept.blend", "Lamp", {"pack": True})):
    with bpy.data.libraries.load(place(name), link=True, **options) as (found, wanted):
        wanted.objects = [wish]
    bpy.context.scene.collection.objects.link(wanted.objects[0])
bpy.ops.wm.save_as_mainfile(filepath=path, relative_remap=False)
os.remove(place("kept.blend"))
"""

# A wall that shows another picture in each of its four frames, and a floor with two tiles. On the
# second wall, keyframes make the sequence go 1, 3, 1, 3.
WALLS = """
import os, sys, bpy
path = sys.argv[-1]
place = lambda name: os.path.join(os.path.dirname(path), name)
bpy.ops.wm.read_factory_settings(use_empty=True)
image = bpy.data.images.new("picture", 8, 8)
image.file_format = "PNG"
for shade, name in enumerate(("wall_0001.png", "wall_0002.png", "wall_0003.png", "wall_0004.png",
                              "floor.1001.png", "floor.1002.png")):
    image.pixels = [shade / 8] * 256
    image.filepath_raw = place(name)
    image.save()
scene = bpy.context.scene
scene.render.engine, scene.cycles.samples, scene.frame_end = "CYCLES", 1, 4
scene.render.resolution_x = scene.render.resolution_y = 16
bpy.ops.mesh.primitive_plane_add(size=9)
wall = bpy.data.materials.new("Wall")
bpy.context.object.data.materials.append(wall)
nodes, links = wall.node_tree.nodes, wall.node_tree.links
picture, glow = nodes.new("ShaderNodeTexImage"), nodes.new("ShaderNodeEmission")
picture.image = bpy.data.images.load(place("wall_0001.png"))
picture.image.source = "SEQUENCE"
links.new(picture.outputs[0], glow.inputs[0])
links.new(glow.outputs[0], next(n for n in nodes if n.type == "OUTPUT_MATERIAL").inputs[0])
tiles = nodes.new("ShaderNodeTexImage")
tiles.image = bpy.data.images.load(place("floor.1001.png"))
tiles.image.source, tiles.image.filepath = "TILED", place("floor.<UDIM>.png")
tiles.image.tiles.new(1002)
scene.camera = bpy.data.objects.new("Camera", bpy.data.cameras.new("Camera"))
scene.camera.location.z = 5
scene.collection.objects.link(scene.camera)
bpy.ops.wm.save_as_mainfile(filepath=path)
picture.image_user.frame_duration = 1
for frame in (1, 2, 3, 4):
    picture.image_user.frame_offset = 0 if frame % 2 else 2
    picture.image_user.keyframe_insert("frame_offset", frame=frame)
bpy.ops.wm.save_as_mainfile(filepath=place("walls-2.blend"))
"""

try:
    BLENDER = apps.find_blender()
except apps.AppError:
    BLENDER = None


def tool(*args, cwd=None):
    env = dict(os.environ, BLENDER=BLENDER, PYTHONPATH=ROOT, PYTHONIOENCODING="utf-8")
    proc = subprocess.run([sys.executable, "-m", "qubera_render"] + list(args),
                          capture_output=True, encoding="utf-8", env=env, timeout=600, cwd=cwd)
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

        def build(script, name):
            path = os.path.join(cls.dir, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            subprocess.run([BLENDER, "-b", "--factory-startup", "-noaudio", "--python-exit-code",
                            "3", "--python-expr", script, "--", path],
                           check=True, capture_output=True, timeout=300)
            return path

        cls.teapot = make("teapot.blend")
        cls.mixed = build(MIXED, "mixed.blend")
        cls.walls = build(WALLS, os.path.join("walls", "walls.blend"))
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
        self.assertEqual(review["ready_for_qubera"], not review["problems_for_qubera"])
        # A Blender that is newer than the one of Qubera saves scenes that Qubera cannot open.
        newer = tuple(map(int, info["saved_with"].split("."))) > QUBERA_BLENDER
        too_new = [text for text in review["problems_for_qubera"]
                   if "the one that Qubera uses" in text]
        self.assertEqual(len(too_new), 1 if newer else 0)
        review["problems_for_qubera"] = [text for text in review["problems_for_qubera"]
                                         if text not in too_new]
        review["missing"] = [os.path.basename(f["path"]) for f in info["files"] if not f["exists"]]
        return code, review

    def test_ready_scene(self):
        code, review = self.check(self.teapot)
        self.assertEqual(code, 0)
        self.assertEqual(review["engine"]["id"], "CYCLES")
        self.assertEqual(review["problems_for_qubera"],
                         ["1 file is outside the .blend, so run pack first"])
        code, _, err = tool("pack", self.teapot, "--out", os.path.join(self.dir, "ready"))
        self.assertEqual(code, 0, err)
        _, review = self.check(os.path.join(self.dir, "ready", "teapot.blend"))
        self.assertEqual(review["problems_for_qubera"], [])

    def test_what_goes_into_the_file_and_what_does_not(self):
        code, review = self.check(self.mixed)
        self.assertEqual((code, review["problems"]), (0, []))
        self.assertEqual(review["notes"], [
            "1 driver uses a Python expression, and the scripts in a scene stay off"])
        stays = ["1 file is used by a linked .blend, so pack that .blend in Blender first",
                 "1 image sequence stays outside the .blend", "1 volume stays outside the .blend",
                 "1 other file stays outside the .blend"]
        self.assertEqual(review["problems_for_qubera"],
                         ["1 file is outside the .blend, so run pack first"] + stays)
        code, stdout, err = tool("pack", self.mixed, "--out", os.path.join(self.dir, "mixed"))
        self.assertEqual(code, 1, err)
        self.assertEqual(sorted(re.sub(r": .*[/\\]", ": ", line.strip())
                                for line in stdout.splitlines()[1:]), [
            "stays outside (image of a linked .blend): bark.png",
            "stays outside (image sequence): part_0001.png",
            "stays outside (other file): lamp.ies", "stays outside (volume): smoke.vdb"])
        os.rename(os.path.join(self.dir, "other.blend"), os.path.join(self.dir, "moved.blend"))
        code, review = self.check(os.path.join(self.dir, "mixed", "mixed.blend"))
        self.assertEqual((code, review["problems"], review["problems_for_qubera"]), (0, [], stays))

    def walls_without(self, *names, scene="walls.blend"):
        """A copy of the walls in a folder of its own, where these pictures are missing."""
        folder = os.path.join(tempfile.mkdtemp(dir=self.dir), "walls")
        shutil.copytree(os.path.dirname(self.walls), folder)
        for name in names:
            os.remove(os.path.join(folder, name))
        with open(os.path.join(folder, "notes.txt"), "w") as f:
            f.write("not a picture")
        return os.path.join(folder, scene)

    def test_missing_pictures(self):
        walls = ["wall_%04d.png" % number for number in (1, 2, 3, 4)]
        for scene, gone, missing in (
                ("walls.blend", [], []), ("walls.blend", walls, walls),
                ("walls.blend", walls[2:3], walls[2:3]), ("walls-2.blend", walls, walls[0:3:2]),
                ("walls.blend", ["floor.1002.png"], ["floor.1002.png"])):
            with self.subTest(scene=scene, gone=gone):
                code, review = self.check(self.walls_without(*gone, scene=scene))
                self.assertEqual((code, review["missing"]), (1 if missing else 0, missing))

    def test_a_film_needs_the_pictures_of_its_own_frames(self):
        scene = self.walls_without("wall_0003.png")
        out = os.path.join(os.path.dirname(scene), "film")
        code, _, err = tool("film", scene, "--out", out, "--device", "cpu", "--frames", "2-3")
        self.assertEqual(code, 2)
        self.assertIn("1 file is missing", err)
        code, _, err = tool("film", scene, "--out", out, "--device", "cpu", "--frames", "1-2,4")
        self.assertEqual(code, 0, err)
        with open(os.path.join(out, "manifest.json")) as f:
            pictures = {frame["sha256"] for frame in json.load(f)["frames"]}
        self.assertEqual(len(pictures), 3, "the sequence stands still")
        # Other pictures in the sequence make another film.
        shutil.copy(os.path.join(os.path.dirname(scene), "wall_0004.png"),
                    os.path.join(os.path.dirname(scene), "wall_0002.png"))
        _, stdout, _ = tool("film", scene, "--out", out, "--device", "cpu", "--frames", "1-2,4")
        self.assertNotIn("from the last time", stdout)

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

    def test_an_old_blender(self):
        with mock.patch.object(apps, "OLDEST", (99, 0)):
            with self.assertRaisesRegex(apps.AppError, "is Blender .*, so install 99.0 or newer"):
                apps.make_example(BLENDER, os.path.join(self.dir, "old.blend"), [])

    def test_missing_file(self):
        code, review = self.check(self.missing)
        self.assertEqual(code, 1)
        self.assertIn("1 file is missing, so put it back", review["problems"])

    def test_pack(self):
        out = os.path.join(self.dir, "packed")
        code, stdout, err = tool("pack", "--json", self.missing, "--out", out)
        self.assertEqual(code, 1, err)
        result = json.loads(stdout)
        self.assertTrue(os.path.isfile(result["scene_file"]))
        self.assertEqual([os.path.basename(f["path"]) for f in result["packed_now"]],
                         ["teapot-floor.png"])
        self.assertEqual([os.path.basename(f["path"]) for f in result["not_packed"]],
                         ["missing.png"])
        code, review = self.check(result["scene_file"])
        self.assertEqual(review["problems"], ["1 file is missing, so put it back"])
        code, _, err = tool("pack", self.missing, "--out", out)
        self.assertEqual(code, 2)
        self.assertIn("is already there. Choose another folder, or add --replace to write "
                      "over it", err)
        self.assertEqual(tool("pack", self.missing, "--out", out, "--replace")[0], 1)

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
        self.assertAlmostEqual(second["total_seconds"],
                               sum(f["seconds"] for f in second["frames"]), 2)
        # A computer without a GPU for Cycles stops here, and does not forget the four frames.
        tool("film", self.teapot, "--out", out, "--resolution", "64x36", "--samples", "4",
             "--frames", "1-4", "--device", "gpu")
        _, _, stdout = self.film("stopped", "--frames", "1-4")
        self.assertIn("4 frames from the last time", stdout)

    @unittest.skipIf(os.name == "nt", "Windows has no interrupt for one program")
    def test_an_interrupt(self):
        out = os.path.join(self.dir, "interrupted")
        with subprocess.Popen(
                [sys.executable, "-m", "qubera_render", "film", self.teapot, "--out", out,
                 "--resolution", "64x36", "--samples", "4", "--device", "cpu"], encoding="utf-8",
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                env=dict(os.environ, BLENDER=BLENDER, PYTHONPATH=ROOT)) as film:
            next(line for line in film.stdout if line.startswith("Frame "))
            film.send_signal(signal.SIGINT)
            _, err = film.communicate(timeout=60)
        self.assertEqual(film.returncode, 130, err)
        self.assertRegex(err, r"Stopped after \d+ of 24 frames\. Run the same command again")

    def test_another_render_in_the_same_folder(self):
        out, _, _ = self.film("shared", "--frames", "1-2")
        _, manifest, _ = self.film("shared", "--frames", "3")
        self.assertEqual([f["frame"] for f in manifest["other_frames"]], [1, 2])
        _, manifest, stdout = self.film("shared", "--frames", "1-3")
        self.assertIn("3 frames from the last time", stdout)
        self.assertNotIn("other_frames", manifest)
        smaller = ["film", self.teapot, "--out", out, "--resolution", "32x18", "--samples", "4",
                   "--device", "cpu", "--frames", "5"]
        code, _, err = tool(*smaller)
        self.assertEqual(code, 2)
        self.assertIn("already has 3 frames of teapot.blend at 64 x 36 with 4 samples, and this "
                      "render is different", err)
        self.assertEqual(len(os.listdir(out)), 5)
        code, _, err = tool(*smaller, "--replace")
        self.assertEqual(code, 0, err)
        self.assertEqual(sorted(os.listdir(out)), ["frame_0005.png", "manifest.json"])
        self.film("shared", "--frames", "6-7", "--resolution", "32x18", "--replace")
        self.assertEqual(sorted(os.listdir(out)), ["film.mp4", "frame_0006.png",
                                                   "frame_0007.png", "manifest.json"])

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
        self.assertIn("ends in .blend, .usdz, .fbx, .glb or .abc", err)

    def test_example_leaves_other_files_alone(self):
        mine = [os.path.join(self.dir, "mine", *name) for name in (
            ["teapot.blend"], ["textures", "dots.png"], ["textures", "teapot-floor.png"])]
        os.makedirs(os.path.dirname(mine[1]))
        for path in mine:
            with open(path, "w") as f:
                f.write("mine")
        code, _, err = tool("example", mine[0])
        self.assertEqual(code, 2)
        self.assertIn("teapot.blend is already there, so choose another name", err)
        code, _, err = tool("example", os.path.join(self.dir, "mine", "another.blend"))
        self.assertEqual(code, 0, err)
        for path in mine:
            with open(path) as f:
                self.assertEqual(f.read(), "mine")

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
        self.assertIn("fix this first", err)

    def test_estimate(self):
        settings = ["--resolution", "160x90", "--samples", "16", "--device", "cpu",
                    "--threads", "2"]
        code, stdout, err = tool("estimate", "--json", self.teapot, *settings)
        self.assertEqual(code, 0, err)
        result = json.loads(stdout)
        self.assertEqual((result["frames"], result["test_frames"]), (24, 3))

        # A loose bound: other work on the machine moves both numbers.
        code, stdout, err = tool("film", "--json", self.teapot, "--out",
                                 os.path.join(self.dir, "all"), *settings)
        self.assertEqual(code, 0, err)
        actual = json.loads(stdout)["total_seconds"]
        self.assertTrue(actual / 4 < result["total_seconds"] < actual * 4,
                        "estimate %.1fs, film %.1fs" % (result["total_seconds"], actual))


if __name__ == "__main__":
    unittest.main()
