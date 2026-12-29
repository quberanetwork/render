# SPDX-FileCopyrightText: 2026 Qubera
# SPDX-License-Identifier: AGPL-3.0-or-later

"""USD, FBX, glTF and Alembic files through the whole tool, next to the same scene as a .blend.

Blender exports the files here, so that these tests need nothing else. Skipped without Blender.
"""

import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
import unittest
import zlib

from tests.test_blender import BLENDER, png_size, tool

# A post with a ball on one side, which moves two meters and turns a quarter in ten frames. The
# options are a list of files to make, each with its own size, speed, axis and unit.
POST = """
import json, math, os, sys, bpy
from mathutils import Matrix
folder, wishes = sys.argv[-2], json.loads(sys.argv[-1])
for name, wish in wishes.items():
    path, size = os.path.join(folder, name), wish.get("size", 1)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.context.preferences.edit.keyframe_new_interpolation_type = "LINEAR"
    scene = bpy.context.scene
    scene.render.fps, scene.frame_start, scene.frame_end = wish.get("fps", 24), 1, 10
    bpy.ops.mesh.primitive_cube_add(size=size, location=(0, 0, size))
    post = bpy.context.object
    bpy.ops.mesh.primitive_uv_sphere_add(radius=size / 3, location=(size * 0.8, 0, size * 1.6))
    bpy.context.object.parent = post
    bpy.context.object.matrix_parent_inverse = Matrix.Translation((0, 0, -size))
    blue = bpy.data.materials.new("Blue")
    surface = next(n for n in blue.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
    surface.inputs["Base Color"].default_value = (0.02, 0.1, 0.8, 1)
    for thing in scene.objects:
        thing.data.materials.append(blue)
    if wish.get("picture"):
        image = bpy.data.images.new("wood", 8, 8)
        image.pixels = [0.1, 0.5, 0.1, 1] * 64
        image.filepath_raw = os.path.join(os.path.dirname(path), "wood.png")
        image.file_format = "PNG"
        image.save()
        shown = blue.node_tree.nodes.new("ShaderNodeTexImage")
        shown.image = image
        blue.node_tree.links.new(shown.outputs[0], surface.inputs["Base Color"])
    for frame, place, turn in ((1, 0, 0), (10, size * 2, math.pi / 2)):
        post.location.x, post.rotation_euler.z = place, turn
        post.keyframe_insert("location", frame=frame)
        post.keyframe_insert("rotation_euler", frame=frame)
    if wish.get("camera"):
        for x in (0, 1):
            title = "Side" if x else "Main"
            camera = bpy.data.objects.new(title, bpy.data.cameras.new(title))
            camera.matrix_world = (Matrix.Translation((size * (1 + x), -size * 9, size * 2))
                                   @ Matrix.Rotation(math.radians(85), 4, "X"))
            scene.collection.objects.link(camera)
            scene.camera = scene.camera or camera
    if wish.get("lamp"):
        lamp = bpy.data.objects.new("Lamp", bpy.data.lights.new("Lamp", "SUN"))
        lamp.matrix_world = Matrix.Rotation(math.radians(40), 4, "X")
        lamp.data.energy = 3
        scene.collection.objects.link(lamp)
    end = os.path.splitext(name)[1]
    if end.startswith(".usd"):
        unit, up = wish.get("unit", "METERS"), wish.get("up", "Z")
        bpy.ops.wm.usd_export(filepath=path, export_animation=True, convert_scene_units=unit,
                              convert_orientation=up != "Z", export_global_up_selection=up,
                              export_global_forward_selection="NEGATIVE_Z" if up == "Y" else "Y")
    elif end == ".fbx":
        bpy.ops.export_scene.fbx(filepath=path)
    elif end in (".glb", ".gltf"):
        kind = "GLB" if end == ".glb" else "GLTF_SEPARATE"
        bpy.ops.export_scene.gltf(filepath=path, export_format=kind, export_cameras=True,
                                  export_lights=True)
    elif end == ".abc":
        bpy.ops.wm.alembic_export(filepath=path)
    bpy.ops.wm.save_as_mainfile(filepath=path + ".blend")
"""

# A box with two animations: it walks for ten frames, or it jumps for twenty.
TAKES = """
import sys, bpy
bpy.context.preferences.edit.keyframe_new_interpolation_type = "LINEAR"
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.mesh.primitive_cube_add()
box = bpy.context.object
box.name = "Box"
for name, axis, end in (("Walk", 0, 10), ("Jump", 2, 20)):
    box.location = 0, 0, 0
    box.animation_data_create().action = bpy.data.actions.new(name)
    box.keyframe_insert("location", frame=1)
    box.location[axis] = 2
    box.keyframe_insert("location", frame=end)
    track = box.animation_data.nla_tracks.new()
    track.name = name
    track.strips.new(name, 1, box.animation_data.action)
    box.animation_data.action = None
bpy.context.scene.frame_end = 20
for path in sys.argv[-2:]:
    if path.endswith(".fbx"):
        bpy.ops.export_scene.fbx(filepath=path, bake_anim_use_nla_strips=False)
    else:
        bpy.ops.export_scene.gltf(filepath=path)
"""

# What a .blend shows on a few of its frames: how far the shapes reach in many directions, and the
# edges of the part of the picture that they fill. Neither depends on the order of the points.
FORM = """
import json, sys, bpy, numpy as np
out, *steps = sys.argv[sys.argv.index("--") + 1:]
scene, found = bpy.context.scene, []
ways = np.array([(np.cos(a) * np.cos(b), np.sin(a) * np.cos(b), np.sin(b))
                 for a in np.arange(16) * np.pi / 8 for b in (-1.2, -0.6, 0, 0.6, 1.2)])
for step in steps:
    scene.frame_set(scene.frame_start + int(step))
    graph, points = bpy.context.evaluated_depsgraph_get(), []
    for shown in graph.object_instances:
        thing = shown.object
        floor = thing.name == "Ground" or thing.type == "MESH" and len(thing.data.vertices) == 4
        if thing.type == "MESH" and not floor:
            near = np.empty(len(thing.data.vertices) * 3, np.float32)
            thing.data.vertices.foreach_get("co", near)
            place = np.array(shown.matrix_world)
            points.append(near.reshape(-1, 3) @ place[:3, :3].T + place[:3, 3])
    points = np.concatenate(points)
    camera = scene.camera.evaluated_get(graph)
    view = np.array(camera.calc_matrix_camera(graph, x=1920, y=1080)
                    @ camera.matrix_world.inverted())
    flat = np.c_[points, np.ones(len(points))] @ view.T
    flat = flat[:, :2] / flat[:, 3:]
    found.append({"reach": (points @ ways.T).max(0).tolist(),
                  "picture": [*flat.min(0).tolist(), *flat.max(0).tolist()]})
with open(out, "w") as f:
    json.dump(found, f)
"""
KINDS = ("usdz", "fbx", "glb", "abc")
SMALL = ["--resolution", "64x36", "--samples", "4", "--device", "cpu"]


def blender(script, *args, scene=()):
    subprocess.run([BLENDER, "-b", "--factory-startup", "-noaudio", "--python-exit-code", "3",
                    *scene, "--python-expr", script, "--", *args],
                   check=True, capture_output=True, timeout=300)


def pixels(path):
    """The pixels of a PNG file, row after row, as (red, green, blue)."""
    with open(path, "rb") as f:
        data = f.read()
    width, height = png_size(path)
    packed, place = b"", 8
    while place < len(data):
        size, kind = struct.unpack(">I4s", data[place:place + 8])
        packed += data[place + 8:place + 8 + size] if kind == b"IDAT" else b""
        place += size + 12
    raw, step, found, above = zlib.decompress(packed), width * 4, [], bytes(width * 4)
    for y in range(height):
        how, line = raw[y * (step + 1)], bytearray(raw[y * (step + 1) + 1:(y + 1) * (step + 1)])
        for i in range(step):
            left, corner = (line[i - 4], above[i - 4]) if i > 3 else (0, 0)
            guess = left + above[i] - corner
            near = min((left, above[i], corner), key=lambda value: abs(guess - value))
            line[i] = (line[i] + (0, left, above[i], (left + above[i]) // 2, near)[how]) % 256
        found += [tuple(line[i:i + 3]) for i in range(0, step, 4)]
        above = bytes(line)
    return found


@unittest.skipIf(BLENDER is None, "Blender not found")
class OtherFilesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="qubera-render-test-")
        cls.dir = cls.tmp.name
        for kind in ("blend",) + KINDS:
            code, _, err = tool("example", cls.path("teapot." + kind))
            assert code == 0, err
        blender(POST, cls.dir, json.dumps({
            "centimeters.usda": {"unit": "CENTIMETERS", "up": "Y", "fps": 25, "camera": True,
                                 "lamp": True},
            "meters.usdc": {"fps": 30, "camera": True, "lamp": True},
            "thirty.fbx": {"fps": 30, "camera": True, "lamp": True},
            "twenty-five.glb": {"fps": 25, "camera": True, "lamp": True},
            "thirty.abc": {"fps": 30, "camera": True},
            os.path.join("Mijn scènes", "Café één (2).gltf"): {"picture": True},
            "huge.usdc": {"size": 5000}, "tiny.fbx": {"size": 0.002}, "tiny.usdz": {"size": 0.002},
            os.path.join("wood", "post.usda"): {"picture": True, "camera": True, "lamp": True},
        }))
        blender(TAKES, cls.path("takes.fbx"), cls.path("takes.glb"))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    @classmethod
    def path(cls, *names):
        return os.path.join(cls.dir, *names)

    def check(self, *args):
        code, out, err = tool("check", "--json", *args)
        self.assertIn(code, (0, 1), err)
        info = json.loads(out)
        scene, = info["scenes"]
        return info, scene

    def form(self, blend, steps=(0, 4, 9)):
        """What a .blend shows, when it is alone in a folder."""
        alone = tempfile.mkdtemp(dir=self.dir)
        shutil.copy(blend, os.path.join(alone, "alone.blend"))
        out = os.path.join(alone, "form.json")
        blender(FORM, out, *map(str, steps), scene=[os.path.join(alone, "alone.blend")])
        with open(out) as f:
            return json.load(f)

    def pack(self, path):
        folder = tempfile.mkdtemp(dir=self.dir)
        code, out, err = tool("pack", "--json", path, "--out", folder)
        self.assertEqual(code, 0, err)
        return json.loads(out)["scene_file"]

    def assert_same_form(self, blend, original, steps=(0, 4, 9)):
        for step, here, there in zip(steps, self.form(blend, steps), self.form(original, steps)):
            for what, most in (("reach", 0.002), ("picture", 0.002)):
                away = max(abs(a - b) for a, b in zip(here[what], there[what]))
                self.assertLess(away / max(1, *map(abs, there[what])), most,
                                "%s of step %d" % (what, step))

    def film(self, path, folder, *options):
        code, out, err = tool("film", path, "--out", self.path(folder), *SMALL, *options)
        self.assertEqual(code, 0, err + out)
        with open(self.path(folder, "manifest.json"), encoding="utf-8") as f:
            manifest = json.load(f)
        return [pixels(self.path(folder, frame["file"])) for frame in manifest["frames"]], out

    def assert_good_picture(self, picture):
        light = sorted(sum(pixel) / 765 for pixel in picture)
        self.assertGreater(light[len(light) * 49 // 50], 0.25, "too dark")
        self.assertLess(light[len(light) // 4], 0.97, "too bright")
        pink = [p for p in picture if p[0] > 180 and p[1] < 80 and p[2] > 180]
        self.assertEqual(pink, [])

    def shows_green(self, picture):
        """Whether the picture on a post, which is green, is there. The post is blue without it."""
        return any(green > 1.5 * max(red, blue, 20) for red, green, blue in picture)

    def test_the_teapot_is_the_same_in_every_file(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                info, scene = self.check(self.path("teapot." + kind))
                self.assertTrue(info["review"]["ready"])
                self.assertEqual((scene["frames"], scene["fps"]), (24, 24))
                self.assertEqual(info["source"]["program"], "Blender")
                # The dots on the floor, and in USD also the light of the room.
                self.assertEqual(info["source"]["counts"]["images"],
                                 {"abc": 0, "usdz": 2}.get(kind, 1))
                blend = self.pack(self.path("teapot." + kind))
                self.assert_same_form(blend, self.path("teapot.blend"), steps=(0, 7, 23))

    def test_films_from_every_file(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                first = 0 if kind == "fbx" else 1
                pictures, _ = self.film(self.path("teapot." + kind), "film-" + kind, "--frames",
                                        "%d-%d" % (first, first + 2))
                self.assertEqual(len(pictures), 3)
                self.assertNotEqual(pictures[0], pictures[2], "it stands still")
                for picture in pictures:
                    self.assert_good_picture(picture)
                if kind != "abc":  # which holds no colors
                    pot = [picture[64 * y + x] for y in range(12, 26) for x in range(26, 38)]
                    red, green, blue = (sum(pixel[i] for pixel in pot) for i in range(3))
                    self.assertGreater(red, green)
                    self.assertGreater(green, blue * 1.2)
                self.assertTrue(os.path.isfile(self.path("film-" + kind, "film.mp4")))

    def test_units_axes_and_speed(self):
        for name, fps in (("centimeters.usda", 25), ("meters.usdc", 30), ("thirty.fbx", 30),
                          ("twenty-five.glb", 25), ("thirty.abc", 30)):
            with self.subTest(name=name):
                info, scene = self.check(self.path(name))
                self.assertEqual((scene["frames"], scene["fps"]), (10, fps))
                self.assertEqual(info["source"]["counts"]["cameras"], 2)
                self.assert_same_form(self.pack(self.path(name)), self.path(name + ".blend"))

    def test_another_camera(self):
        for name in ("meters.usdc", "meters.usdc.blend"):
            with self.subTest(name=name):
                _, scene = self.check(self.path(name), "--camera", "side")
                self.assertEqual(scene["camera"], "Side")
                code, _, err = tool("check", self.path(name), "--camera", "Drone")
                self.assertEqual(code, 2)
                self.assertRegex(err, "there is no camera called Drone; .*Main.*Side")

    def test_a_new_camera(self):
        info, scene = self.check(self.path("thirty.fbx"), "--camera", "new")
        self.assertEqual(scene["camera"], "Added camera")
        self.assertIn("a camera that shows the whole model", info["source"]["added"])
        _, out = self.film(self.path("thirty.fbx"), "main", "--frames", "1",
                           "--resolution", "36x64")
        self.assertIn("Camera    Main (--camera new shows the whole model)", out)
        self.assertIn("the scene is made for 1920 x 1080, so look at the edges of the picture. "
                      "--resolution 36x20 shows all of it", out)
        _, out, _ = tool("check", self.path("thirty.fbx"))
        self.assertRegex(out, r"Camera +Main \(--camera new shows the whole model\)")

    def test_an_upright_film_shows_the_whole_model(self):
        pictures, _ = self.film(self.path("thirty.fbx"), "upright", "--frames", "0,9",
                                "--resolution", "36x64", "--camera", "new")
        for picture in pictures:
            blue = [number % 36 for number, (red, _, blue) in enumerate(picture) if blue > 2 * red]
            self.assertTrue(blue)
            self.assertTrue(0 < min(blue) and max(blue) < 35, "it is cut off at a side")

    def test_another_animation(self):
        for name in ("takes.fbx", "takes.glb"):
            with self.subTest(name=name):
                for option, frames, axis in ((["--animation", "walk"], 10, 0),
                                             (["--animation", "Jump"], 20, 2)):
                    info, scene = self.check(self.path(name), *option)
                    self.assertEqual(scene["frames"], frames)
                    self.assertRegex(" ".join(info["source"]["notes"]), "the file has 2 animations "
                                     r"\(.*\); this one is (Box\|)?" + option[1].capitalize())
                    size = info["source"]["size_meters"]
                    self.assertAlmostEqual(size[axis], 4, 2)
                    self.assertAlmostEqual(size[2 - axis], 2, 2)
                code, _, err = tool("check", self.path(name), "--animation", "Fly")
                self.assertEqual(code, 2)
                self.assertRegex(err, "there is no animation called Fly; the file has .*Walk")
        code, _, err = tool("check", self.path("teapot.blend"), "--animation", "Walk")
        self.assertEqual(code, 2)
        self.assertIn("choose the animation in Blender", err)

    def test_without_camera_and_light(self):
        for name in ("huge.usdc", "tiny.fbx", "tiny.usdz",
                     os.path.join("Mijn scènes", "Café één (2).gltf")):
            with self.subTest(name=name):
                info, _ = self.check(self.path(name))
                added = " ".join(info["source"]["added"])
                self.assertIn("a camera that shows the whole model", added)
                self.assertIn("light", added)
                folder = "bare-" + str(abs(hash(name)))
                pictures, out = self.film(self.path(name), folder, "--frames",
                                          "0,9" if name.endswith("fbx") else "1,10")
                self.assertIn("Added", out)
                self.assertNotEqual(*pictures)
                for picture in pictures:
                    self.assert_good_picture(picture)
                self.assertEqual(self.shows_green(pictures[0]), name.endswith("gltf"))
                form, = self.form(self.pack(self.path(name)), steps=(5,))
                left, low, right, high = form["picture"]
                self.assertTrue(-1 <= left < right <= 1 and -1 <= low < high <= 1, form["picture"])
                self.assertGreater(max(right - left, high - low), 0.6, "it is small in the picture")

    def test_a_picture_that_is_not_there(self):
        scene = self.path("wood", "post.usda")
        info, _ = self.check(scene)
        self.assertEqual([os.path.basename(f["path"]) for f in info["files"]], ["wood.png"])
        self.assertTrue(info["review"]["ready"])
        pictures, _ = self.film(scene, "wooden", "--frames", "1")
        self.assertTrue(self.shows_green(pictures[0]))
        folder = tempfile.mkdtemp(dir=self.dir)
        shutil.copy(scene, folder)
        lonely = os.path.join(folder, "post.usda")
        code, out, _ = tool("check", lonely)
        self.assertEqual(code, 1)
        self.assertRegex(out, r"missing: .*wood\.png")
        code, _, err = tool("film", lonely, "--out", os.path.join(folder, "film"), *SMALL)
        self.assertEqual(code, 2)
        self.assertRegex(err, r"1 file is missing \(.*wood\.png\)\. Put it next to post\.usda, "
                         "add --textures and its folder, or add --allow-missing")
        pictures, _ = self.film(lonely, os.path.join(folder, "film"), "--frames", "1",
                                "--allow-missing")
        self.assert_good_picture(pictures[0])
        self.assertFalse(self.shows_green(pictures[0]))
        code, out, _ = tool("pack", lonely, "--out", os.path.join(folder, "packed"))
        self.assertEqual(code, 1)
        self.assertRegex(out, r"missing \(image\): .*wood\.png")
        shutil.copy(info["files"][0]["path"], folder)
        self.assertTrue(self.check(lonely)[0]["review"]["ready"])

    def test_a_folder_with_textures(self):
        folder, stock = (os.path.join(os.path.realpath(self.dir), "order", name)
                         for name in ("scenes", "stock"))
        os.makedirs(folder)
        os.makedirs(stock)
        scene = shutil.copy(self.path("wood", "post.usda"), folder)
        code, out, _ = tool("check", scene, "--textures", stock)
        self.assertEqual(code, 1)
        self.assertEqual(re.findall("looked in: (.*)", out), [stock, folder])
        self.assertIn("- 1 file is missing, so put it next to post.usda, or add --textures and "
                      "its folder", out)
        shutil.copytree(self.path("wood", "textures"), os.path.join(stock, "house", "wood"))
        info, _ = self.check(scene, "--textures", stock)
        self.assertEqual([f["path"] for f in info["files"]],
                         [os.path.join(stock, "house", "wood", "wood.png")])
        self.assertTrue(info["review"]["ready"])
        pictures, _ = self.film(scene, "from-stock", "--frames", "1", "--textures", stock)
        self.assertTrue(self.shows_green(pictures[0]))

    def test_pictures_in_another_folder(self):
        """A project has its scenes in one folder and its pictures in another."""
        with open(self.path("wood", "post.usda"), encoding="utf-8") as f:
            text = f.read()
        picture = re.search(r"@([^@]*wood\.png)@", text)[1]
        for name, place in (("near", "../pictures/wood.png"),
                            ("full", self.path("full", "pictures", "wood.png"))):
            with self.subTest(name=name):
                for folder in ("scenes", "pictures"):
                    os.makedirs(self.path(name, folder))
                shutil.copy(self.path("wood", picture), self.path(name, "pictures"))
                scene = self.path(name, "scenes", "shot.usda")
                with open(scene, "w", encoding="utf-8") as f:
                    f.write(text.replace(picture, place.replace("\\", "/")))
                info, _ = self.check(scene)
                self.assertEqual([f["exists"] for f in info["files"]], [True])
                self.assertTrue(info["review"]["ready"])

    def test_go_on_where_it_stopped(self):
        scene = self.path("again.usdz")
        shutil.copy(self.path("teapot.usdz"), scene)
        self.film(scene, "again", "--frames", "1-2")
        os.remove(self.path("again", "frame_0002.png"))
        os.utime(self.path("again", "frame_0001.png"), (1, 1))
        _, out = self.film(scene, "again", "--frames", "1-3")
        self.assertIn("1 frame from the last time", out)
        self.assertEqual(os.stat(self.path("again", "frame_0001.png")).st_mtime, 1)
        shutil.copy(self.path("tiny.usdz"), scene)  # another scene with the same name
        code, _, err = tool("film", scene, "--out", self.path("again"), *SMALL, "--frames", "1-3")
        self.assertEqual(code, 2)
        self.assertIn("already has 3 frames of again.usdz", err)

    def test_estimate(self):
        code, out, err = tool("estimate", "--json", self.path("teapot.glb"), *SMALL)
        self.assertEqual(code, 0, err)
        result = json.loads(out)
        self.assertEqual((result["frames"], result["test_frames"]), (24, 3))

    def test_a_packed_scene_is_ready_for_qubera(self):
        blend = self.pack(self.path("teapot.usdz"))
        info, _ = self.check(blend)
        self.assertEqual([text for text in info["review"]["problems_for_qubera"]
                          if "the one that Qubera uses" not in text], [])
        info, _ = self.check(self.path("teapot.usdz"))
        self.assertIn("run pack first, because Qubera renders a .blend file",
                      info["review"]["problems_for_qubera"])

    def test_files_that_are_something_else(self):
        for name, data in (("empty.fbx", b""), ("text.usdz", b"hello"), ("half.glb", None),
                           ("half.abc", None), ("half.usdz", None), ("half.fbx", None)):
            with self.subTest(name=name):
                if data is None:
                    with open(self.path("teapot" + name[4:]), "rb") as f:
                        data = f.read()
                    data = data[:len(data) // 3]
                with open(self.path(name), "wb") as f:
                    f.write(data)
                code, out, err = tool("check", self.path(name))
                self.assertEqual((code, out), (2, ""))
                self.assertIn(name + ": ", err)
                self.assertNotIn("Traceback", err)
                self.assertEqual(len(err.strip().splitlines()), 1)

    def test_a_part_that_is_not_there(self):
        folder = tempfile.mkdtemp(dir=self.dir)
        lonely = os.path.join(folder, "one.gltf")
        shutil.copy(self.path("Mijn scènes", "Café één (2).gltf"), lonely)
        code, _, err = tool("check", lonely)
        self.assertEqual(code, 2)
        self.assertRegex(err, r"put .*\.bin beside this file, or save the scene as \.glb")
        scene = os.path.join(folder, "two.usda")
        with open(scene, "w", encoding="utf-8") as f:
            f.write('#usda 1.0\n(\n    subLayers = [@./gone.usda@]\n)\n'
                    'def Mesh "A"\n{\n    int[] faceVertexCounts = [3]\n'
                    '    int[] faceVertexIndices = [0, 1, 2]\n'
                    '    point3f[] points = [(0, 0, 0), (1, 0, 0), (0, 1, 0)]\n}\n')
        info, _ = self.check(scene)
        self.assertEqual(info["source"]["lost"],
                         ["gone.usda, a part of this scene: put it in the folder of the file"])


if __name__ == "__main__":
    unittest.main()
