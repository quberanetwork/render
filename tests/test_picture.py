# SPDX-FileCopyrightText: 2026 Qubera
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The picture that check makes with --picture. Skipped without Blender."""

import json
import os
import re
import tempfile
import unittest

from tests.test_blender import BLENDER, png_size, tool
from tests.test_other_files import blender, pixels

# An upright film with only a background, which is red in frame 1, green in 3 and blue in 5.
COLORS = """
import sys, bpy
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.context.preferences.edit.keyframe_new_interpolation_type = "CONSTANT"
scene = bpy.context.scene
scene.render.engine, scene.view_settings.view_transform = "CYCLES", "Standard"
scene.cycles.samples = 1
scene.frame_start, scene.frame_end, scene.frame_step = 1, 6, 2
scene.render.resolution_x, scene.render.resolution_y = 90, 160
scene.camera = bpy.data.objects.new("Camera", bpy.data.cameras.new("Camera"))
scene.collection.objects.link(scene.camera)
scene.world = bpy.data.worlds.new("World")
light = scene.world.node_tree.nodes["Background"].inputs["Color"]
for frame, color in (1, (1, 0, 0, 1)), (3, (0, 1, 0, 1)), (5, (0, 0, 1, 1)):
    light.default_value = color
    light.keyframe_insert("default_value", frame=frame)
bpy.ops.wm.save_as_mainfile(filepath=sys.argv[-1])
"""


@unittest.skipIf(BLENDER is None, "Blender not found")
class PictureTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="qubera-render-test-")
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name

    def check(self, name, status=0):
        """Check a scene in the folder, with a picture. Returns what the row about it says."""
        code, out, err = tool("check", name, "--picture", cwd=self.dir)
        self.assertEqual(code, status, err + out)
        return re.search("(?m)^  Picture +(.*)$", out).group(1)

    def test_the_first_the_middle_and_the_last_frame(self):
        blender(COLORS, os.path.join(self.dir, "colors.blend"))
        for _ in range(2):  # the second one takes the place of the first
            self.assertEqual(self.check("colors.blend"),
                             "colors-picture.png, with frames 1, 3 and 5")
        self.assertEqual(sorted(os.listdir(self.dir)), ["colors-picture.png", "colors.blend"])
        picture = os.path.join(self.dir, "colors-picture.png")
        self.assertEqual(png_size(picture), (3 * 90 + 2 * 8, 160))
        row = pixels(picture)[80 * 286:81 * 286]
        for name, xs, color in (("first", (9, 80), (255, 0, 0)), ("line", (90, 97), (255,) * 3),
                                ("middle", (107, 178), (0, 255, 0)),
                                ("last", (205, 276), (0, 0, 255))):
            for x in xs:
                with self.subTest(name=name, x=x):
                    self.assertLess(max(abs(a - b) for a, b in zip(row[x], color)), 9, row[x])

    def test_a_model_that_stands_still(self):
        with open(os.path.join(self.dir, "model.obj"), "w", encoding="utf-8") as f:
            f.write("v 0 0 0\nv 1 0 0\nv 0 1 0\nv 0 0 1\nf 1 2 3\nf 1 2 4\nf 1 3 4\nf 2 3 4\n")
        self.assertEqual(self.check("model.obj"), "model-picture.png, with frame 1")
        picture = os.path.join(self.dir, "model-picture.png")
        self.assertEqual(png_size(picture), (640, 360))
        self.assertGreater(len(set(pixels(picture))), 9, "it is empty")

    def test_a_scene_that_is_not_ready(self):
        for name, option in ("eevee.blend", ["--engine", "eevee"]), ("gone.blend", ["--missing"]):
            code, _, err = tool("example", name, *option, "--samples", "1", "--resolution", "64x36",
                                cwd=self.dir)
            self.assertEqual(code, 0, err)
        self.assertEqual(self.check("eevee.blend", 1), "none, fix what is below first")
        self.assertEqual(self.check("gone.blend", 1), "gone-picture.png, with frames 1, 13 and 24")
        _, out, _ = tool("check", "--json", "--picture", "eevee.blend", cwd=self.dir)
        self.assertIsNone(json.loads(out)["picture"])
        self.assertFalse(os.path.exists(os.path.join(self.dir, "eevee-picture.png")))


if __name__ == "__main__":
    unittest.main()
