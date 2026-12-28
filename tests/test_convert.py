"""The converter by itself: movement that is easy to lose, materials of other render programs, and
files that are broken or that want to read something else.

Every file is made here, so these tests need nothing but Blender. Skipped without Blender.
"""

import base64
import json
import math
import os
import shutil
import struct
import subprocess
import tempfile
import unittest
import zipfile
import zlib
from concurrent.futures import ThreadPoolExecutor

from tests.test_blender import BLENDER, ROOT

CONVERT = os.path.join(ROOT, "qubera_render", "probes", "blender_convert.py")
OTHER_FILE = "Save your scene as USD or FBX, then use that file."

# A tube on three bones that bends, with a form that grows and shrinks past its own size, a camera
# that zooms, a lamp that fades and a ball that comes and goes.
PUPPET = """
import math, os, sys, bpy
folder = sys.argv[-1]
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.context.preferences.edit.keyframe_new_interpolation_type = "LINEAR"
scene = bpy.context.scene
scene.frame_start, scene.frame_end = 1, 12
def link(name, data):
    owner = bpy.data.objects.new(name, data)
    scene.collection.objects.link(owner)
    return owner
rings, points, faces = 13, [], []
for ring in range(rings):
    for corner in range(8):
        angle = corner * math.pi / 4
        points.append((0.2 * math.cos(angle), 0.2 * math.sin(angle), ring / (rings - 1) * 3))
for ring in range(rings - 1):
    for corner in range(8):
        a, b = ring * 8 + corner, ring * 8 + (corner + 1) % 8
        faces.append((a, b, b + 8, a + 8))
mesh = bpy.data.meshes.new("Tube")
mesh.from_pydata(points, [], faces)
tube = link("Tube", mesh)
rig = link("Rig", bpy.data.armatures.new("Rig"))
bpy.context.view_layer.objects.active = rig
bpy.ops.object.mode_set(mode="EDIT")
above = None
for number in range(3):
    bone = rig.data.edit_bones.new("Bone %d" % number)
    bone.head, bone.tail, bone.parent = (0, 0, number), (0, 0, number + 1), above
    above = bone
bpy.ops.object.mode_set(mode="OBJECT")
for number in range(3):
    group = tube.vertex_groups.new(name="Bone %d" % number)
    for index, point in enumerate(points):
        weight = max(0.0, 1 - abs(point[2] - number - 0.5))
        if number == 0 and point[2] < 0.5 or number == 2 and point[2] > 2.5:
            weight = 1.0
        if weight:
            group.add([index], weight, "REPLACE")
tube.parent = rig
modifier = tube.modifiers.new("Armature", "ARMATURE")
modifier.object = rig
tube.shape_key_add(name="Basis")
wide = tube.shape_key_add(name="Wide")
for index, point in enumerate(points):
    wide.data[index].co = (point[0] * 2, point[1] * 2, point[2])
wide.slider_min, wide.slider_max = -1, 2
for frame, value in ((1, 0), (6, 1), (12, 0.2)):
    wide.value = value
    wide.keyframe_insert("value", frame=frame)
for number in (1, 2):
    bone = rig.pose.bones["Bone %d" % number]
    bone.rotation_mode = "XYZ"
    for frame, angle in ((1, 0), (6, 0.7), (12, -0.5)):
        bone.rotation_euler = (angle, 0, angle / 2)
        bone.keyframe_insert("rotation_euler", frame=frame)
bpy.ops.mesh.primitive_uv_sphere_add(segments=8, ring_count=6, radius=0.3)
ball = bpy.context.object
ball.name = ball.data.name = "Ball"
for frame, place in ((1, (-1, 0, 1)), (12, (-2, 1, 3))):  # with a movement of its own
    ball.location = place
    ball.keyframe_insert("location", frame=frame)
camera = link("Camera", bpy.data.cameras.new("Camera"))
camera.location, camera.rotation_euler = (1, -9, 2), (math.radians(88), 0, math.radians(6))
for frame, lens in ((1, 35), (12, 60)):
    camera.data.lens = lens
    camera.data.keyframe_insert("lens", frame=frame)
scene.camera = camera
lamp = link("Lamp", bpy.data.lights.new("Lamp", "POINT"))
lamp.location, lamp.data.energy = (2, -4, 5), 500
bpy.ops.wm.save_as_mainfile(filepath=os.path.join(folder, "puppet.blend"))
at = lambda ending: os.path.join(folder, "puppet." + ending)
bpy.ops.wm.usd_export(filepath=at("usdc"), export_animation=True, export_armatures=True,
                      export_shapekeys=True)
bpy.ops.export_scene.fbx(filepath=at("fbx"), bake_anim=True, add_leaf_bones=False)
bpy.ops.export_scene.gltf(filepath=at("glb"), export_format="GLB", export_cameras=True,
                          export_lights=True)
bpy.ops.wm.alembic_export(filepath=at("abc"), start=1, end=12)
"""

# What a scene shows on some frames: the points of each shape, the camera, lamps and colors.
LOOK = """
import json, os, sys, bpy
out, frames = sys.argv[-2], json.loads(sys.argv[-1])
scene, found = bpy.context.scene, []
for frame in frames:
    scene.frame_set(frame)
    graph = bpy.context.evaluated_depsgraph_get()
    state = {"shapes": {}, "lamps": {}, "colors": {}, "hidden": sorted(
        thing.name for thing in scene.objects if thing.hide_render)}
    for shown in graph.object_instances:
        thing = shown.object
        if thing.type == "MESH" and thing.name != "Ground":
            state["shapes"].setdefault(thing.name, []).extend(
                [round(part, 5) for part in shown.matrix_world @ point.co]
                for point in thing.data.vertices)
        elif thing.type == "LIGHT":
            state["lamps"][thing.name] = [thing.data.energy, *thing.data.color]
    camera = scene.camera.evaluated_get(graph)
    state["lens"] = camera.data.sensor_width / camera.data.lens
    state["views"] = {thing.name: seen.ortho_scale if seen.type == "ORTHO"
                      else seen.sensor_width / seen.lens for thing in scene.objects
                      if thing.type == "CAMERA" for seen in [thing.evaluated_get(graph).data]}
    state["looks"] = [-part for part in camera.matrix_world.to_3x3().normalized().col[2]]
    state["camera"] = camera.name
    for material in bpy.data.materials:
        tree = material.evaluated_get(graph).node_tree
        for node in tree.nodes:
            if node.bl_idname == "ShaderNodeBsdfPrincipled":
                state["colors"][material.name] = {name: (
                    "picture" if node.inputs[name].is_linked else
                    list(value) if hasattr(value, "__len__") else value) for name in (
                        "Base Color", "Metallic", "Roughness", "Emission Color",
                        "Transmission Weight") for value in [node.inputs[name].default_value]}
    found.append(state)
facts = {"states": found, "size": [scene.render.resolution_x, scene.render.resolution_y],
         "world": [node.bl_idname for node in scene.world.node_tree.nodes] if scene.world else None,
         "loose": len(bpy.data.cache_files) + len(bpy.data.libraries) + sum(
             1 for image in bpy.data.images if image.source == "FILE" and not image.packed_file),
         "pictures": [image.name for image in bpy.data.images if image.packed_file],
         "objects": [thing.name for thing in scene.objects]}
with open(out, "w") as f:
    json.dump(facts, f)
"""

# The same points, as USD itself works them out: skins, forms, places and time.
USD_POINTS = """
import json, sys
from pxr import Gf, Usd, UsdGeom, UsdSkel
path, out, frames = sys.argv[-3], sys.argv[-2], json.loads(sys.argv[-1])
stage = Usd.Stage.Open(path)
for prim in list(stage.Traverse()):
    if prim.IsA(UsdSkel.Root):
        UsdSkel.BakeSkinning(UsdSkel.Root(prim), Gf.Interval.GetFullInterval())
units, up, found = UsdGeom.GetStageMetersPerUnit(stage), UsdGeom.GetStageUpAxis(stage), []
for frame in frames:
    state = {}
    for prim in stage.Traverse():
        if prim.IsA(UsdGeom.Mesh):
            place = UsdGeom.Imageable(prim).ComputeLocalToWorldTransform(frame)
            points = [place.Transform(Gf.Vec3d(point)) * units
                      for point in UsdGeom.Mesh(prim).GetPointsAttr().Get(frame)]
            state[prim.GetName()] = [[p[0], -p[2], p[1]] if up == "Y" else list(p) for p in points]
    found.append(state)
with open(out, "w") as f:
    json.dump(found, f)
"""

BOX = """
    def Mesh "%s" (prepend apiSchemas = ["MaterialBindingAPI"])
    {
        int[] faceVertexCounts = [4, 4, 4, 4, 4, 4]
        int[] faceVertexIndices = [0,1,3,2, 2,3,5,4, 4,5,7,6, 6,7,1,0, 1,7,5,3, 6,0,2,4]
        point3f[] points = [(-1,-1,1), (1,-1,1), (-1,1,1), (1,1,1), (-1,1,-1), (1,1,-1), (-1,-1,-1), (1,-1,-1)]
        texCoord2f[] primvars:st = [(0,0),(1,0),(1,1),(0,1),(0,0),(1,0),(1,1),(0,1),(0,0),(1,0),(1,1),(0,1),(0,0),(1,0),(1,1),(0,1),(0,0),(1,0),(1,1),(0,1),(0,0),(1,0),(1,1),(0,1)] (interpolation = "faceVarying")
        uniform token subdivisionScheme = "none"
%s
    }
"""


def usd(inside, head="", start=1, end=12):
    """A USD file as text."""
    return """#usda 1.0
(
    defaultPrim = "World"
    metersPerUnit = 1
    upAxis = "Z"
    startTimeCode = %d
    endTimeCode = %d
    timeCodesPerSecond = 24
%s
)
def Xform "World"
{
%s
}
""" % (start, end, head, inside)


def box(name="Box", more=""):
    return BOX % (name, more)


def png(color, size=8):
    """A picture of one color."""
    rows = (b"\0" + bytes(color) * size) * size

    def part(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(
            ">I", zlib.crc32(kind + data))

    return b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack(
        ">IIBBBBB", size, size, 8, 2, 0, 0, 0)) + part(b"IDAT", zlib.compress(rows)) + part(
            b"IEND", b"")


def matrix(rows):
    return "( %s )" % ", ".join("(%s)" % ", ".join("%.9g" % part for part in row) for row in rows)


def turned(angle, size=(1, 1, 1), place=(0, 0, 0)):
    """A size, a turn around X and a place, in the way that USD writes them."""
    c, s = math.cos(angle), math.sin(angle)
    rows = [(1, 0, 0), (0, c, s), (0, -s, c)]
    return [[part * size[n] for part in row] + [0] for n, row in enumerate(rows)] + [[*place, 1]]


def quaternion(angle):
    return "(%.9g, %.9g, 0, 0)" % (math.cos(angle / 2), math.sin(angle / 2))


def skinned(size, forms=False):
    """A box on two bones. Each bone has SIZE when it rests, and the second one turns."""
    rest = [turned(0, size), turned(0.3, (1, 1, 1), (0, 0, 1 / size[2]))]
    bind = [rest[0], [[sum(rest[1][r][k] * rest[0][k][c] for k in range(4)) for c in range(4)]
                      for r in range(4)]]
    moves = {frame: 0.3 + 0.1 * (frame - 1) for frame in range(1, 13)}
    more = """
        uniform token[] skel:joints = ["a", "a/b"]
        int[] primvars:skel:jointIndices = [1,1,1,1,0,0,0,0] (elementSize = 1; interpolation = "vertex")
        float[] primvars:skel:jointWeights = [1,1,1,1,1,1,1,1] (elementSize = 1; interpolation = "vertex")
        rel skel:skeleton = </World/Figure/Bones>
"""
    form = ""
    if forms:
        more += """
        uniform token[] skel:blendShapes = ["big"]
        rel skel:blendShapeTargets = </World/Figure/Skin/big>
        def BlendShape "big"
        {
            uniform vector3f[] offsets = [(1,0,0), (1,0,0), (1,0,0), (1,0,0), (0,0,0), (0,0,0), (0,0,0), (0,0,0)]
            %s
        }
""" % ("""uniform vector3f[] inbetweens:half = [(0,2,0), (0,2,0), (0,2,0), (0,2,0), (0,0,0), (0,0,0), (0,0,0), (0,0,0)] (weight = 0.5)"""
            if forms == "between" else "")
        form = """
            uniform token[] blendShapes = ["big"]
            float[] blendShapeWeights.timeSamples = { 1: [-1], 6: [0.5], 12: [1.5] }
"""
    skin = box("Skin", more).replace('["MaterialBindingAPI"]', '["SkelBindingAPI"]')
    return """
    def SkelRoot "Figure" (prepend apiSchemas = ["SkelBindingAPI"])
    {
        rel skel:animationSource = </World/Figure/Moves>
        def Skeleton "Bones" (prepend apiSchemas = ["SkelBindingAPI"])
        {
            uniform token[] joints = ["a", "a/b"]
            uniform matrix4d[] bindTransforms = [%s]
            uniform matrix4d[] restTransforms = [%s]
        }
        def SkelAnimation "Moves"
        {
            uniform token[] joints = ["a", "a/b"]
            float3[] translations = [(0, 0, 0), (0, 0, %.9g)]
            quatf[] rotations.timeSamples = { %s }
            half3[] scales = [(%s), (1, 1, 1)]
%s
        }
%s
    }
""" % (", ".join(map(matrix, bind)), ", ".join(map(matrix, rest)), 1 / size[2],
       ", ".join("%d: [(1, 0, 0, 0), %s]" % (frame, quaternion(angle))
                 for frame, angle in moves.items()), ", ".join(map(str, size)), form, skin)


def shader(name, kind, settings, output):
    return """
    def Material "%s"
    {
        token outputs:%s.connect = </World/%s/shader.outputs:out>
        def Shader "shader"
        {
            uniform token info:id = "%s"
            %s
            token outputs:out
        }
    }
""" % (name, output, name, kind, "\n            ".join(settings))


@unittest.skipUnless(BLENDER, "Blender is not installed")
class ConvertTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        cls.addClassCleanup(shutil.rmtree, cls.dir)
        subprocess.run([BLENDER, "-b", "--factory-startup", "-noaudio", "--python-exit-code", "3",
                        "--python-expr", PUPPET, "--", cls.dir],
                       check=True, capture_output=True, timeout=300)

    def path(self, *names):
        return os.path.join(self.dir, *names)

    def write(self, name, data):
        path = self.path(*name.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data if isinstance(data, bytes) else data.encode("utf-8"))
        return path

    def convert(self, path, **options):
        """The report of one file. The .blend stands alone in a new folder."""
        out = tempfile.mkdtemp(dir=self.dir)
        options = dict(options, file=path, blend=os.path.join(out, "scene.blend"))
        report = os.path.join(out, "report.json")
        done = subprocess.run(
            [BLENDER, "--background", "--factory-startup", "-noaudio", "--disable-autoexec",
             "--offline-mode", "--python-exit-code", "3", "--python", CONVERT, "--", report,
             json.dumps(options)], capture_output=True, encoding="utf-8", errors="replace",
            timeout=300)
        self.assertEqual(done.returncode, 0, done.stdout[-2000:] + done.stderr[-2000:])
        with open(report, encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(sorted(os.listdir(out)), sorted(
            ["report.json"] + ([] if "error" in data else ["scene.blend"])), "files were left")
        return data

    def look(self, blend, frames=(1,)):
        """What is in a .blend, seen from an empty folder."""
        folder = tempfile.mkdtemp(dir=self.dir)
        blend = shutil.copy(blend, folder)
        out = os.path.join(folder, "look.json")
        subprocess.run([BLENDER, "-b", "--factory-startup", "-noaudio", "--python-exit-code", "3",
                        blend, "--python-expr", LOOK, "--", out, json.dumps(list(frames))],
                       check=True, capture_output=True, timeout=300)
        with open(out) as f:
            return json.load(f)

    def usd_points(self, path, frames):
        out = os.path.join(tempfile.mkdtemp(dir=self.dir), "points.json")
        subprocess.run([BLENDER, "-b", "--factory-startup", "-noaudio", "--python-exit-code", "3",
                        "--python-expr", USD_POINTS, "--", path, out, json.dumps(list(frames))],
                       check=True, capture_output=True, timeout=300)
        with open(out) as f:
            return json.load(f)

    def scene(self, name, data, frames=(1,), **options):
        """Write, convert and look: (report, what is in the .blend)."""
        report = self.convert(self.write(name, data), **options)
        self.assertNotIn("error", report)
        found = self.look(report["scene_file"], frames)
        self.assertEqual(found["loose"], 0, "the .blend needs another file")
        return report, found

    def assert_same_points(self, these, those, most):
        self.assertEqual(len(these), len(those))
        away = max(abs(a - b) for one, two in zip(these, those) for a, b in zip(one, two))
        self.assertLess(away, most)

    # Movement ------------------------------------------------------------------------------

    def test_bones_forms_and_zoom_in_every_kind(self):
        frames = (1, 4, 6, 9, 12)
        wanted = self.look(self.path("puppet.blend"), frames)["states"]
        corners = [(x, y, z) for x in (-1, 0, 1) for y in (-1, 0, 1) for z in (-1, 0, 1)]

        def reach(points):  # how far a shape comes in every direction
            return [max(sum(a * b for a, b in zip(point, way)) for point in points)
                    for way in corners]

        for kind in ("usdc", "fbx", "glb", "abc"):
            with self.subTest(kind=kind):
                report = self.convert(self.path("puppet." + kind))
                self.assertNotIn("error", report)
                first = report["frame_start"] - 1  # FBX counts from zero
                found = self.look(report["scene_file"], [frame + first for frame in frames])
                self.assertEqual(found["loose"], 0)
                for frame, here, there in zip(frames, found["states"], wanted):
                    for shape in ("Tube", "Ball"):
                        points, = [points for name, points in here["shapes"].items()
                                   if shape in name]
                        away = max(abs(a - b) for a, b in zip(
                            reach(points), reach(there["shapes"][shape])))
                        self.assertLess(away, 0.004, "%s on frame %d" % (shape, frame))
                    if kind != "glb":  # a glTF file from Blender has no zoom
                        self.assertAlmostEqual(here["lens"], there["lens"], 3)

    def test_skins_that_blender_leaves_still(self):
        """Bones that are mirrored, that have a size or that lean, and forms between two others."""
        cases = {"plain": ((1, 1, 1), False), "sized": ((0.05, 0.05, 0.05), False),
                 "mirrored": ((-1, 1, 1), False), "leaning": ((1, 1, 2.5), False),
                 "past-its-form": ((1, 1, 1), True), "between": ((1, 1, 1), "between")}
        frames = (1, 4, 6, 9, 12)
        for name, (size, forms) in cases.items():
            with self.subTest(name=name):
                text = usd(skinned(size, forms))
                _, found = self.scene(name + ".usda", text, frames)
                wanted = self.usd_points(self.path(name + ".usda"), frames)
                for frame, here, there in zip(frames, found["states"], wanted):
                    self.assert_same_points(here["shapes"]["Skin"], there["Skin"], 0.002)

    def test_things_that_change_in_usd(self):
        """A lamp that fades, a box that comes and goes, one with new points on every frame, and a
        shape that gets more faces."""
        text = usd(box("Still") + box("Shy", '        token visibility.timeSamples = { 1: '
                                      '"inherited", 5: "invisible", 9: "inherited" }')
                   + box("Soft").replace("point3f[] points = [", "point3f[] points.timeSamples = {"
                                         " 1: [").replace("(1,-1,-1)]", "(1,-1,-1)], 12: [(-1,-1,9),"
                                                          " (1,-1,1), (-1,1,1), (1,1,1), (-1,1,-1),"
                                                          " (1,1,-1), (-1,-1,-1), (1,-1,-1)] }")
                   + """
    def Mesh "Splash"
    {
        int[] faceVertexCounts.timeSamples = { 1: [3], 7: [3, 3] }
        int[] faceVertexIndices.timeSamples = { 1: [0, 1, 2], 7: [0, 1, 2, 2, 1, 3] }
        point3f[] points.timeSamples = { 1: [(4,0,0), (5,0,0), (4,0,1)], 7: [(4,0,0), (5,0,0), (4,0,1), (5,0,3)] }
        uniform token subdivisionScheme = "none"
    }
    def SphereLight "Lamp"
    {
        float inputs:radius = 0.2
        float inputs:intensity.timeSamples = { 1: 100, 12: 10 }
        double3 xformOp:translate = (0, -6, 4)
        uniform token[] xformOpOrder = ["xformOp:translate"]
    }""")
        report, found = self.scene("changes.usda", text, (1, 6, 7, 12))
        first, sixth, seventh, last = found["states"]
        self.assertEqual([state["hidden"] for state in found["states"]], [[], ["Shy"], ["Shy"], []])
        self.assertAlmostEqual(first["lamps"]["Lamp"][0] / last["lamps"]["Lamp"][0], 10, 3)
        self.assertEqual([len(state["shapes"]["Splash"]) for state in found["states"]],
                         [3, 3, 4, 4])
        heights = [max(point[2] for point in state["shapes"]["Soft"]) for state in found["states"]]
        for here, there in zip(heights, (1, 1 + 8 * 5 / 11, 1 + 8 * 6 / 11, 9)):
            self.assertAlmostEqual(here, there, 3)
        self.assertEqual(report["lost"], [])

    def test_a_film_that_starts_before_frame_0(self):
        """Blender counts from 0. The cameras have a tiny film, a film that shrinks and no depth."""
        cameras = "".join("""
    def Camera "%s"
    {
        token projection = "%s"
        float focalLength%s
        float horizontalAperture%s
        float verticalAperture = 0.005
        double3 xformOp:translate = (0, 0, 20)
        uniform token[] xformOpOrder = ["xformOp:translate"]
    }""" % line for line in (
                ("Tiny", "perspective", " = 0.035", " = 0.009"),
                ("Zoom", "perspective", ".timeSamples = { -10: 0.02, 10: 0.05 }", " = 0.009"),
                ("Film", "perspective", " = 35", ".timeSamples = { -10: 36, 10: 18 }"),
                ("Flat", "orthographic", " = 50", " = 60")))
        text = usd(box("Box", """
        double3 xformOp:translate.timeSamples = { -10: (0, 0, 0), 0: (1, 0, 0), 10: (1, 5, 0) }
        uniform token[] xformOpOrder = ["xformOp:translate"]""") + box("Soft").replace(
            "point3f[] points = [", "point3f[] points.timeSamples = { -10: [").replace(
                "(1,-1,-1)]", "(1,-1,-1)], 10: [(-1,-1,9), (1,-1,1), (-1,1,1), (1,1,1), (-1,1,-1),"
                " (1,1,-1), (-1,-1,-1), (1,-1,-1)] }") + cameras, start=-10, end=10)
        report, found = self.scene("early.usda", text, (0, 10, 20))
        self.assertEqual((report["frame_start"], report["frame_end"]), (0, 20))
        self.assertIn("frame -10 of the file is frame 0 of the film", report["notes"])
        wanted = self.usd_points(self.path("early.usda"), (-10, 0, 10))
        views = ((9 / 35, 9 / 20, 36 / 35, 6), (9 / 35, 9 / 35, 27 / 35, 6),
                 (9 / 35, 9 / 50, 18 / 35, 6))
        for here, there, view in zip(found["states"], wanted, views):
            for name in ("Box", "Soft"):
                self.assert_same_points(here["shapes"][name], there[name], 0.001)
            for name, wide in zip(("Tiny", "Zoom", "Film", "Flat"), view):
                self.assertAlmostEqual(here["views"][name], wide, 3, name)

    def test_round_things_with_a_color_of_their_own(self):
        text = usd("".join("""
    def %s "%s"
    {
        color3f[] primvars:displayColor = [(0.8, 0.2, 0.1)]
    }""" % (kind, kind) for kind in ("Sphere", "Cylinder", "Cone", "Capsule", "Cube")), end=1)
        report, found = self.scene("round.usda", text)
        self.assertIn("a material in the color of 5 shapes", report["added"])
        for name, points in found["states"][0]["shapes"].items():
            most = max(math.hypot(x, y) for x, y, z in points)
            self.assertAlmostEqual(most, {"Cube": 2 ** 0.5, "Capsule": 0.5}.get(name, 1), 3, name)
            self.assertGreater(len(points), 7 if name == "Cube" else 64, name)
        color, = [color["Base Color"] for color in found["states"][0]["colors"].values()]
        for here, there in zip(color, (0.8, 0.2, 0.1)):
            self.assertAlmostEqual(here, there, 3)

    def test_things_that_change_in_fbx(self):
        """Blender reads places and bones. A lamp that fades, a box that comes and goes, one that is
        hidden, a camera with a target and a shape in three levels of detail need more."""
        _, found = self.scene("changes.fbx", FBX, (0, 4, 8, 12, 24))
        lamps = [state["lamps"]["Lamp"] for state in found["states"]]
        self.assertAlmostEqual(lamps[0][0] / lamps[3][0], 5, 3)
        self.assertAlmostEqual(lamps[0][0], lamps[4][0], 3)
        self.assertAlmostEqual(lamps[4][3], 0.2, 3)
        self.assertEqual([state["hidden"] for state in found["states"]],
                         [[], [], ["Small"], ["Small"], []])
        self.assertIn("Far_LOD0", found["objects"])
        for name in ("Far_LOD1", "Shut", "Behind"):
            self.assertNotIn(name, found["objects"])
        for state in found["states"]:  # it stands at (0, -5, 1) meters, and looks at the big box
            box = state["shapes"]["Big"]
            way = [sum(point[n] for point in box) / len(box) - place
                   for n, place in enumerate((0, -5, 1))]
            for here, there in zip(state["looks"], way):
                self.assertAlmostEqual(here, there / math.hypot(*way), 3)

    # Materials and light --------------------------------------------------------------------

    def test_materials_of_other_render_programs(self):
        self.write("looks/red.png", png((200, 20, 20)))
        bound = "        rel material:binding = </World/%s>"
        text = usd("".join(box("Box_" + name, bound % name) for name in (
            "Arnold", "Vray", "Mtlx", "Pxr", "Lost", "Plain")) + shader(
                "Arnold", "arnold:standard_surface", [
                    "color3f inputs:base_color = (0.1, 0.5, 0.2)", "float inputs:base = 1",
                    "float inputs:metalness = 1", "float inputs:specular_roughness = 0.35"],
                "arnold:surface") + shader(
                "Vray", "VRayMtl", [
                    "color3f inputs:diffuse = (0.7, 0.1, 0.1)",
                    "float inputs:reflect_glossiness = 0.8"], "vray:surface") + shader(
                "Mtlx", "ND_standard_surface_surfaceshader", [
                    "color3f inputs:base_color = (0.2, 0.3, 0.9)", "float inputs:transmission = 1"],
                "mtlx:surface") + shader(
                "Pxr", "PxrSurface", ["color3f inputs:diffuseColor = (0.3, 0.6, 0.9)"],
                "ri:surface") + """
    def Material "Lost"
    {
        token outputs:surface.connect = </World/Lost/shader.outputs:surface>
        def Shader "shader"
        {
            uniform token info:id = "UsdPreviewSurface"
            color3f inputs:diffuseColor.connect = </World/Lost/wood.outputs:rgb>
            color3f inputs:emissiveColor.connect = </World/Lost/wood.outputs:rgb>
            token outputs:surface
        }
        def Shader "wood"
        {
            uniform token info:id = "UsdUVTexture"
            asset inputs:file = @wood.png@
            float3 outputs:rgb
        }
    }
    def Material "Plain"
    {
        token outputs:surface.connect = </World/Plain/shader.outputs:surface>
        def Shader "shader"
        {
            uniform token info:id = "UsdPreviewSurface"
            color3f inputs:diffuseColor.connect = </World/Plain/tex.outputs:rgb>
            token outputs:surface
        }
        def Shader "tex"
        {
            uniform token info:id = "UsdUVTexture"
            asset inputs:file = @C:/work/pictures/red.png@
            float3 outputs:rgb
        }
    }""", end=1)
        report, found = self.scene("looks/looks.usda", text)
        colors = found["states"][0]["colors"]

        def same(name, setting, wanted):
            here = colors[name][setting]
            for a, b in zip(here if isinstance(here, list) else [here],
                            wanted if isinstance(wanted, tuple) else (wanted,)):
                self.assertAlmostEqual(a, b, 3, "%s of %s" % (setting, name))

        same("Arnold", "Base Color", (0.1, 0.5, 0.2))
        same("Arnold", "Metallic", 1)
        same("Arnold", "Roughness", 0.35)
        same("Vray", "Base Color", (0.7, 0.1, 0.1))
        same("Vray", "Roughness", 0.2)
        same("Mtlx", "Base Color", (0.2, 0.3, 0.9))
        same("Mtlx", "Transmission Weight", 1)
        same("Pxr", "Base Color", (0.3, 0.6, 0.9))
        same("Lost", "Base Color", (colors["Lost"]["Base Color"][0],) * 3)
        self.assertTrue(0.4 < colors["Lost"]["Base Color"][0] < 0.9, "it is not gray")
        same("Lost", "Emission Color", (0, 0, 0))
        self.assertEqual(colors["Plain"]["Base Color"], "picture")
        self.assertEqual(found["pictures"], ["red.png"])
        self.assertEqual(report["lost"], [
            "texture wood.png of material Lost, with a plain color in its place"])
        for maker in ("Arnold", "V-Ray", "MaterialX", "RenderMan"):
            self.assertTrue(any("made for %s" % maker in note for note in report["notes"]), maker)

    def test_light_of_the_sky(self):
        self.write("sky/sky.png", png((90, 120, 200)))
        for name, line in (("sky", "asset inputs:texture:file = @sky.png@"), ("plain", "")):
            with self.subTest(name=name):
                report, found = self.scene("sky/%s.usda" % name, usd(box() + """
    def DomeLight "Sky"
    {
        float inputs:intensity = 1.5
        %s
    }""" % line, end=1))
                self.assertEqual("ShaderNodeTexEnvironment" in found["world"], name == "sky")
                self.assertFalse(any("light" in text for text in report["added"]), report["added"])

    def test_the_camera_that_the_file_marks(self):
        cameras = "".join("""
    def Camera "%s"
    {
        float horizontalAperture = 36
        float verticalAperture = 24
        float focalLength = 35
        double3 xformOp:translate = (%d, 0, 12)
        uniform token[] xformOpOrder = ["xformOp:translate"]
    }""" % (name, place) for name, place in (("First", 0), ("Second", 1)))
        report, found = self.scene("marked.usda", usd(box() + cameras + """
    def RenderSettings "Settings"
    {
        rel camera = </World/Second>
        uniform int2 resolution = (1280, 960)
    }""", end=1))
        self.assertEqual((report["camera"], found["size"]), ("Second", [1280, 960]))
        self.assertEqual(self.convert(self.path("marked.usda"), camera="first")["camera"], "First")
        wrong = self.convert(self.path("marked.usda"), camera="Third")
        self.assertEqual(wrong["code"], "no_camera")
        self.assertIn("First and Second", wrong["error"])

    # Files from a stranger ------------------------------------------------------------------

    def test_nothing_outside_the_folder(self):
        """A file can name any path. Nothing outside its own folder may end up in the scene."""
        secret = self.write("secret.png", png((255, 0, 255)))
        self.write("secret.usda", usd(box("Secret")))
        folder = self.path("inside")
        os.makedirs(folder)
        try:
            os.symlink(self.path("secret.png"), os.path.join(folder, "link.png"))
        except OSError:  # Windows asks for more rights
            pass
        far = secret.replace("\\", "/")
        paths = ("../secret.png", far, "file://" + far, "link.png", "./x/../../secret.png")
        files = {}
        for number, path in enumerate(paths):
            files["texture%d.usda" % number] = usd(box("Box", (
                "        rel material:binding = </World/Look>")) + """
    def Material "Look"
    {
        token outputs:surface.connect = </World/Look/shader.outputs:surface>
        def Shader "shader"
        {
            uniform token info:id = "UsdPreviewSurface"
            color3f inputs:diffuseColor.connect = </World/Look/tex.outputs:rgb>
            token outputs:surface
        }
        def Shader "tex"
        {
            uniform token info:id = "UsdUVTexture"
            asset inputs:file = @%s@
            float3 outputs:rgb
        }
    }""" % path, end=1)
            files["box%d.gltf" % number] = gltf(path)
            files["box%d.obj" % number] = "mtllib box%d.mtl\nv 0 0 0\nv 1 0 0\nv 0 1 0\nusemtl a\n" \
                                          "f 1 2 3\n" % number
            files["box%d.mtl" % number] = "newmtl a\nKd 1 1 1\nmap_Kd %s\n" % path
            files["box%d.fbx" % number] = FBX.replace("PICTURE", path)
        files["layer.usda"] = usd(box()).replace('defaultPrim = "World"', 'defaultPrim = "World"\n'
                                                 "    subLayers = [@../secret.usda@]")
        files["part.usda"] = usd(box() + '    def "Part" (references = @%s@</World>) {}'
                                 % self.path("secret.usda").replace("\\", "/"))
        files["payload.usda"] = usd(box() + '    def "Part" (payload = @../secret.usda@) {}')
        for name, data in files.items():
            self.write("inside/" + name, data)
        names = [name for name in files if not name.endswith(".mtl")]
        with ThreadPoolExecutor(4) as pool:
            reports = list(pool.map(lambda name: self.convert(
                self.path("inside", name), folder=folder), names))
        for name, report in zip(names, reports):
            with self.subTest(name=name):
                self.assertNotIn("error", report)
                self.assertFalse(any(f["exists"] and "secret" in os.path.realpath(f["path"])
                                     for f in report["files"]), report["files"])
                self.assertEqual(report["counts"]["images"], 0)
                self.assertEqual(report["counts"]["meshes"], 3 if name.endswith("fbx") else 1)
        # The same files on your own computer, when you say that it is fine.
        report = self.convert(self.path("inside", "texture0.usda"), outside=True)
        self.assertEqual(report["counts"]["images"], 1)

    def test_zip_files(self):
        def make(name, entries, how=zipfile.ZIP_DEFLATED):
            path = self.path(name)
            with zipfile.ZipFile(path, "w", how) as archive:
                for entry, data in entries:
                    archive.writestr(entry, data)
            return path

        scene = usd(box("Zipped", "        rel material:binding = </World/Look>") + shader(
            "Look", "UsdPreviewSurface", ["color3f inputs:diffuseColor = (0, 0, 1)"], "surface"),
                    end=1)
        report = self.convert(make("good.zip", [
            ("__MACOSX/._shot.usda", b"x"), ("My film/shot.usda", scene),
            ("My film/parts/other.usda", usd(box("Other")))]))
        self.assertNotIn("error", report)
        self.assertEqual(report["counts"]["meshes"], 1)
        link = zipfile.ZipInfo("link.usda")
        link.external_attr = 0o120777 << 16
        cases = {
            "up.zip": ([("../up.usda", scene)], "outside", "unreadable"),
            "root.zip": ([("/tmp/up.usda", scene)], "outside", "unreadable"),
            "link.zip": ([(link, "/etc/hosts")], OTHER_FILE, "unreadable"),
            "nothing.zip": ([("read me.txt", "hello")], OTHER_FILE, "unreadable"),
            "many.zip": ([("%d.txt" % n, "") for n in range(20001)], "20001 files", "too_big"),
        }
        for name, (entries, words, code) in cases.items():
            with self.subTest(name=name):
                report = self.convert(make(name, entries))
                self.assertIn(words, report["error"])
                self.assertEqual(report["code"], code)
        with open(make("bomb.zip", [("scene.usda", scene), ("more.txt", "x")]), "rb") as f:
            data = bytearray(f.read())
        place = data.find(b"PK\x01\x02")
        while place >= 0:  # each file in it says that it is 4 GB
            data[place + 24:place + 28] = b"\xf0\xff\xff\xff"
            place = data.find(b"PK\x01\x02", place + 4)
        report = self.convert(self.write("bomb.zip", bytes(data)))
        self.assertEqual(report["code"], "too_big", report["error"])
        with open(make("locked.zip", [("scene.usda", scene)]), "rb") as f:
            data = bytearray(f.read())
        for mark, place in ((b"PK\x01\x02", 8), (b"PK\x03\x04", 6)):
            data[data.index(mark) + place] |= 1
        report = self.convert(self.write("locked.zip", bytes(data)))
        self.assertIn("password", report["error"])

    def test_broken_files(self):
        """One clear sentence, and no scene."""
        files = {"empty" + kind: b"" for kind in (".usda", ".usdz", ".fbx", ".glb", ".abc", ".zip")}
        files.update({"noise" + kind: bytes(range(7, 256)) * 40 for kind in (
            ".usd", ".usdz", ".fbx", ".glb", ".abc", ".zip", ".ply", ".stl")})
        for kind in ("usdc", "fbx", "glb", "abc"):
            with open(self.path("puppet." + kind), "rb") as f:
                data = f.read()
            for part in (0.3, 0.9):
                files["cut%d.%s" % (part * 10, kind)] = data[:int(len(data) * part)]
        files.update({
            "page.fbx": b"<!DOCTYPE html><html><body>404</body></html>",
            "scene.c4d": b"QC4DC4D6" * 9, "scene.max": b"\xd0\xcf\x11\xe0" * 9,
            "text.usda": b"hello",
            "no-shape.usda": usd('    def Xform "Empty" {}').encode(),
            "hidden.usda": usd(box("Box", '        token visibility = "invisible"')).encode(),
            "long.usda": usd(box("Box", "        double3 xformOp:translate.timeSamples = { 1: (0, 0"
                                 ", 0), 900000000: (1, 1, 1) }\n        uniform token[] "
                                 'xformOpOrder = ["xformOp:translate"]'), end=900000000).encode(),
            "loop.gltf": gltf("", nodes=[{"children": [1]}, {"children": [0], "mesh": 0}]).encode(),
            "far.gltf": gltf("", count=2 ** 31 - 1).encode(),
            "old.gltf": json.dumps({"asset": {"version": "1.0"}}).encode(),
        })
        codes = {"no-shape.usda": "no_shapes", "hidden.usda": "no_shapes", "long.usda": "too_big"}
        for name, data in files.items():
            self.write("broken/" + name, data)
        with ThreadPoolExecutor(4) as pool:
            reports = dict(zip(files, pool.map(
                lambda name: self.convert(self.path("broken", name)), files)))
        for name, report in reports.items():
            with self.subTest(name=name):
                self.assertEqual(sorted(report), ["code", "error", "seconds"], report)
                self.assertEqual(report["code"], codes.get(name, "unreadable"), report["error"])
                self.assertEqual(len(report["error"].splitlines()), 1)
                self.assertLess(len(report["error"]), 300)
        for name in ("scene.c4d", "scene.max"):
            self.assertEqual(reports[name]["error"], OTHER_FILE)

    def test_names_of_a_stranger(self):
        """Names go into the report, so they stay short and on one line."""
        name = "x" * 3000
        report = self.convert(self.write("names.gltf", gltf(name + ".png", material="a\nb\t" + name)))
        self.assertNotIn("error", report)
        for line in report["lost"] + report["notes"] + report["added"]:
            self.assertLess(len(line), 300)
            self.assertNotIn("\n", line)
        self.assertEqual(report["counts"]["missing_images"], 1)


def gltf(picture, nodes=None, count=3, material="Look"):
    """One triangle with a picture, as glTF."""
    data = struct.pack("<9f", 0, 0, 0, 1, 0, 0, 0, 1, 0) + struct.pack("<6f", 0, 0, 1, 0, 0, 1)
    scene = {
        "asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": [0]}],
        "nodes": nodes or [{"mesh": 0}],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0, "TEXCOORD_0": 1},
                                    "material": 0}]}],
        "materials": [{"name": material}],
        "accessors": [{"bufferView": 0, "componentType": 5126, "count": count, "type": "VEC3",
                       "min": [0, 0, 0], "max": [1, 1, 0]},
                      {"bufferView": 1, "componentType": 5126, "count": count, "type": "VEC2"}],
        "bufferViews": [{"buffer": 0, "byteLength": 36}, {"buffer": 0, "byteOffset": 36,
                                                          "byteLength": 24}],
        "buffers": [{"byteLength": 60, "uri": "data:application/octet-stream;base64,"
                     + base64.b64encode(data).decode()}],
    }
    if picture:
        scene.update(images=[{"uri": picture}], textures=[{"source": 0}])
        scene["materials"][0]["pbrMetallicRoughness"] = {"baseColorTexture": {"index": 0}}
    return json.dumps(scene)


def fbx():
    """A small FBX file in its text form, as Maya and 3ds Max write it: two boxes, a hidden box with
    another one on it, a lamp that fades, a camera with a target, and a shape in three levels of
    detail."""
    tick, objects, links = 46186158000 // 24, [], []
    corners = [(x, y, z) for z in (-1, 1) for y in (-1, 1) for x in (-1, 1)]
    index = "0,2,3,-2,4,5,7,-7,0,1,5,-5,2,6,7,-4,0,4,6,-3,1,3,7,-6"

    def add(number, name, kind, title, inside):
        objects.append('\t%s: %d, "%s::%s", "%s" {\n%s\n\t}\n' % (
            name, number, title[0], title[1], kind, inside))

    def settings(*lines):
        return "\t\tProperties70:  {\n%s\t\t}" % "".join("\t\t\tP: %s\n" % line for line in lines)

    def model(number, name, kind, place, parent=0, *more):
        add(number, "Model", kind, ("Model", name), settings(
            '"Lcl Translation", "Lcl Translation", "", "A",%g,%g,%g' % place, *more))
        links.append('"OO",%d,%d' % (number, parent))

    def shape(number, name, size, place, parent=0, *more):
        points = ",".join(str(part * size / 2) for corner in corners for part in corner)
        add(number + 1, "Geometry", "Mesh", ("Geometry", name), (
            "\t\tVertices: *24 {\n\t\t\ta: %s\n\t\t}\n\t\tPolygonVertexIndex: *24 {\n\t\t\ta: %s\n"
            "\t\t}\n\t\tGeometryVersion: 124" % (points, index)))
        model(number, name, "Mesh", place, parent, *more)
        links.append('"OO",%d,%d' % (number + 1, number))
        links.append('"OO",90,%d' % number)

    def change(number, owner, setting, parts, how=4):
        add(number, "AnimationCurveNode", "", ("AnimCurveNode", setting), settings(*(
            '"d|%s", "Number", "", "A",%g' % (part, keys[0][1]) for part, keys in parts.items())))
        links.append('"OO",%d,81' % number)
        links.append('"OP",%d,%d, "%s"' % (number, owner, setting))
        for n, (part, keys) in enumerate(parts.items()):
            add(number + n + 1, "AnimationCurve", "", ("AnimCurve", ""), (
                "\t\tDefault: 0\n\t\tKeyVer: 4008\n\t\tKeyTime: *%d {\n\t\t\ta: %s\n\t\t}\n"
                "\t\tKeyValueFloat: *%d {\n\t\t\ta: %s\n\t\t}\n\t\tKeyAttrFlags: *1 {\n\t\t\ta: %d"
                "\n\t\t}\n\t\tKeyAttrDataFloat: *4 {\n\t\t\ta: 0,0,0,0\n\t\t}\n\t\tKeyAttrRefCount:"
                " *1 {\n\t\t\ta: %d\n\t\t}" % (
                    len(keys), ",".join(str(frame * tick) for frame, _ in keys), len(keys),
                    ",".join(str(value) for _, value in keys), how, len(keys))))
            links.append('"OP",%d,%d, "d|%s"' % (number + n + 1, number, part))

    add(80, "AnimationStack", "", ("AnimStack", "Take 001"), settings(
        '"LocalStop", "KTime", "Time", "",%d' % (24 * tick)))
    add(81, "AnimationLayer", "", ("AnimLayer", "Base"), "")
    links.append('"OO",81,80')
    add(90, "Material", "", ("Material", "Paint"), "\t\tVersion: 102\n\t\tShadingModel: \"lambert\""
        "\n" + settings('"DiffuseColor", "Color", "", "A",0.8,0.1,0.1'))
    add(91, "Texture", "", ("Texture", "Wood"), "\t\tType: \"TextureVideoClip\"\n\t\tFileName: "
        "\"PICTURE\"\n\t\tRelativeFilename: \"PICTURE\"")
    links.append('"OP",91,90, "DiffuseColor"')
    shape(100, "Big", 100, (0, 50, 0))
    shape(110, "Small", 40, (120, 20, 0))
    shape(170, "Shut", 40, (60, 20, 90), 0, '"Show", "bool", "", "",0')
    shape(180, "Behind", 10, (0, 40, 0), 170)
    model(120, "Far", "LodGroup", (-150, 20, 0))
    add(121, "NodeAttribute", "LodGroup", ("NodeAttribute", "Far"), '\t\tTypeFlags: "LodGroup"')
    links.append('"OO",121,120')
    for level in range(3):
        shape(130 + 10 * level, "Far_LOD%d" % level, 40 + level, (0, 0, 0), 120)
    model(200, "Lamp", "Light", (-150, 250, 250))
    add(201, "NodeAttribute", "Light", ("NodeAttribute", "Lamp"), settings(
        '"Color", "Color", "", "A",1,1,1', '"Intensity", "Number", "", "A",100')
        + '\n\t\tTypeFlags: "Light"')
    model(210, "Shot", "Camera", (0, 100, 500))
    add(211, "NodeAttribute", "Camera", ("NodeAttribute", "Shot"), settings(
        '"FocalLength", "Number", "", "A",35', '"ApertureMode", "enum", "", "",3')
        + '\n\t\tTypeFlags: "Camera"')
    model(220, "Shot.Target", "Null", (0, 50, 0))
    links += ['"OO",201,200', '"OO",211,210', '"OP",220,210, "LookAtProperty"']
    slide = [(0, 0), (24, 60)]
    change(300, 100, "Lcl Translation", {"X": slide, "Y": [(0, 50), (24, 50)], "Z": [(0, 0)]})
    change(310, 220, "Lcl Translation", {"X": slide, "Y": [(0, 50), (24, 50)], "Z": [(0, 0)]})
    change(320, 110, "Visibility", {"Visibility": [(0, 1), (8, 0), (16, 1)]}, 2)
    change(330, 201, "Intensity", {"Intensity": [(0, 100), (12, 20), (24, 100)]})
    change(340, 201, "Color", {"X": [(0, 1)], "Y": [(0, 1), (24, 0.5)], "Z": [(0, 1), (24, 0.2)]})
    return """; FBX 7.4.0 project file
FBXHeaderExtension:  {
	FBXHeaderVersion: 1003
	FBXVersion: 7400
	SceneInfo: "SceneInfo::GlobalInfo", "UserData" {
		Type: "UserData"
		Version: 100
		Properties70:  {
			P: "Original|ApplicationName", "KString", "", "", "3ds Max"
			P: "Original|ApplicationVersion", "KString", "", "", "2025"
		}
	}
}
GlobalSettings:  {
	Version: 1000
	Properties70:  {
		P: "UpAxis", "int", "Integer", "",1
		P: "UpAxisSign", "int", "Integer", "",1
		P: "FrontAxis", "int", "Integer", "",2
		P: "FrontAxisSign", "int", "Integer", "",1
		P: "CoordAxis", "int", "Integer", "",0
		P: "CoordAxisSign", "int", "Integer", "",1
		P: "UnitScaleFactor", "double", "Number", "",1
		P: "TimeMode", "enum", "", "",11
	}
}
Objects:  {
%s}
Connections:  {
%s}
Takes:  {
	Current: "Take 001"
	Take: "Take 001" {
		LocalTime: 0,%d
	}
}
""" % ("".join(objects), "".join("\tC: %s\n" % link for link in links), 24 * tick)


FBX = fbx()


if __name__ == "__main__":
    unittest.main()
