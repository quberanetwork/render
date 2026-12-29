# SPDX-FileCopyrightText: 2026 Qubera
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The converter by itself: movement that is easy to lose, materials of other render programs, and
files that are broken or that want to read something else.

Every file is made here, so these tests need nothing but Blender. Skipped without Blender.
"""

import base64
import json
import math
import os
import re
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
from mathutils import Euler, Vector
out, frames = sys.argv[-2], json.loads(sys.argv[-1])
scene, found = bpy.context.scene, []
for frame in frames:
    scene.frame_set(frame)
    graph = bpy.context.evaluated_depsgraph_get()
    state = {"shapes": {}, "clouds": {}, "lamps": {}, "colors": {}, "paints": {}, "shifts": {},
             "relief": {},
             "hidden": sorted(thing.name for thing in scene.objects if thing.hide_render)}
    for shown in graph.object_instances:
        thing = shown.object
        if getattr(thing.data, "materials", None):
            tint = getattr(thing.data, "color_attributes", None)
            state["paints"][thing.name] = [thing.data.materials[0].name, [
                round(part, 3) for part in tint[0].data[0].color] if tint else None]
        if thing.type == "MESH" and thing.name != "Ground":
            state["shapes"].setdefault(thing.name, []).extend(
                [round(part, 5) for part in shown.matrix_world @ point.co]
                for point in thing.data.vertices)
        elif thing.type == "VOLUME":
            ends = [shown.matrix_world @ Vector(corner) for corner in thing.bound_box]
            state["clouds"][thing.name] = [sorted(grid.name for grid in thing.data.grids), max(
                corner.z for corner in ends), [paint.name for paint in thing.data.materials]]
        elif thing.type == "LIGHT":
            state["lamps"][thing.name] = [thing.data.energy, *thing.data.color]
    camera = scene.camera.evaluated_get(graph)
    state["lens"] = camera.data.sensor_width / camera.data.lens
    state["views"] = {thing.name: seen.ortho_scale if seen.type == "ORTHO"
                      else seen.sensor_width / seen.lens for thing in scene.objects
                      if thing.type == "CAMERA" for seen in [thing.evaluated_get(graph).data]}
    state["looks"] = [-part for part in camera.matrix_world.to_3x3().normalized().col[2]]
    state["camera"] = camera.name
    state["far"] = camera.matrix_world.translation.length
    state["sky"] = [
        node.inputs["Strength"].default_value if node.bl_idname == "ShaderNodeBackground" else
        [round(part, 5) for row in Euler(node.inputs["Rotation"].default_value).to_matrix()
         for part in row] for node in (scene.world.node_tree.nodes if scene.world else ())
        if node.bl_idname in ("ShaderNodeBackground", "ShaderNodeMapping")]
    for material in bpy.data.materials:
        tree = material.evaluated_get(graph).node_tree
        state["relief"][material.name] = {
            link.to_socket.name: round(link.from_node.inputs["Distance"].default_value, 6)
            for link in tree.links if link.from_node.bl_idname == "ShaderNodeBump"}
        for node in tree.nodes:
            if node.bl_idname == "ShaderNodeBsdfPrincipled":
                state["colors"][material.name] = {name: (
                    "picture" if node.inputs[name].is_linked else
                    list(value) if hasattr(value, "__len__") else value) for name in (
                        "Base Color", "Metallic", "Roughness", "Emission Color",
                        "Transmission Weight", "Alpha", "Emission Strength", "Coat Tint") for value in [
                            node.inputs[name].default_value]}
            elif node.bl_idname == "ShaderNodeMapping":
                state["shifts"][material.name] = [*node.inputs["Location"].default_value[:2],
                                                  node.inputs["Rotation"].default_value[2],
                                                  *node.inputs["Scale"].default_value[:2]]
    found.append(state)
facts = {"states": found, "size": [scene.render.resolution_x, scene.render.resolution_y],
         "view": scene.view_settings.view_transform,
         "world": [node.bl_idname for node in scene.world.node_tree.nodes] if scene.world else None,
         "faint": scene.eevee.light_threshold, "mirrors": scene.eevee.use_raytracing,
         "loose": len(bpy.data.cache_files) + len(bpy.data.libraries) + sum(
             1 for image in bpy.data.images if image.source in ("FILE", "TILED")
             and not image.packed_files) + sum(1 for cloud in bpy.data.volumes if cloud.filepath),
         "pictures": [image.name for image in bpy.data.images if image.packed_file],
         "tiles": {image.name: sorted(tile.number for tile in image.tiles)
                   for image in bpy.data.images if image.source == "TILED"},
         "objects": [thing.name for thing in scene.objects]}
with open(out, "w") as f:
    json.dump(facts, f)
"""

# The color of a material in the middle of each of 8 by 8 places on a square of 1 by 1.
BAKE = """
import json, sys, bpy
out, scene, found = sys.argv[-1], bpy.context.scene, {}
scene.render.engine, scene.cycles.device, scene.cycles.samples = "CYCLES", "CPU", 1
scene.cycles.use_denoising, scene.render.bake.margin = False, 0
picture = bpy.data.images.new("bake", 8, 8, float_buffer=True)
picture.colorspace_settings.name = "Non-Color"
for thing in [thing for thing in scene.objects if thing.name.startswith("Flat")]:
    tree = thing.material_slots[0].material.node_tree
    shader = next(n for n in tree.nodes if n.bl_idname == "ShaderNodeBsdfPrincipled")
    glow, target = tree.nodes.new("ShaderNodeEmission"), tree.nodes.new("ShaderNodeTexImage")
    tree.links.new(shader.inputs["Base Color"].links[0].from_socket, glow.inputs[0])
    tree.links.new(glow.outputs[0], next(
        n for n in tree.nodes if n.bl_idname == "ShaderNodeOutputMaterial").inputs[0])
    target.image, tree.nodes.active = picture, target
    bpy.ops.object.select_all(action="DESELECT")
    thing.select_set(True)
    bpy.context.view_layer.objects.active = thing
    bpy.ops.object.bake(type="EMIT")
    colors = list(picture.pixels)
    found[thing.name] = [[colors[4 * (8 * y + x):][:3] for x in range(8)] for y in range(8)]
with open(out, "w") as f:
    json.dump(found, f)
"""

# Smoke for three frames, as Houdini writes it: two parts with one name, a part that glows, and one
# that says how fast it goes. Each part is a cube that is 2, 4 and 6 meters wide, or 1 meter.
SMOKE = """
import os, sys, openvdb
for number in (1, 2, 3):
    grids = []
    for name, wide in (("density", 5), ("density", 10 * number), ("flame", 5), ("speed", 5)):
        grid = openvdb.Vec3SGrid() if name == "speed" else openvdb.FloatGrid()
        grid.name, grid.transform = name, openvdb.createLinearTransform(voxelSize=0.2)
        grid.fill((-wide // 2, -wide // 2, 0), (wide // 2 - 1, wide // 2 - 1, wide - 1),
                  (0, 0, 1) if name == "speed" else 0.8, active=True)
        grids.append(grid)
    openvdb.write(os.path.join(sys.argv[-1], "smoke.%d.vdb" % (1000 + number)), grids=grids)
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


def skinned(size, forms=False, moves=None):
    """A box on two bones. Each bone has SIZE when it rests, and the second one turns."""
    rest = [turned(0, size), turned(0.3, (1, 1, 1), (0, 0, 1 / size[2]))]
    bind = [rest[0], [[sum(rest[1][r][k] * rest[0][k][c] for k in range(4)) for c in range(4)]
                      for r in range(4)]]
    moves = moves or {frame: 0.3 + 0.1 * (frame - 1) for frame in range(1, 13)}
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


def flat(name, reach=1):
    """A square of 1 by 1, with the material that has its name. Its texture runs from 0 to REACH."""
    return """
    def Mesh "Flat%s" (prepend apiSchemas = ["MaterialBindingAPI"])
    {
        int[] faceVertexCounts = [4]
        int[] faceVertexIndices = [0, 1, 2, 3]
        point3f[] points = [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)]
        texCoord2f[] primvars:st = [(0, 0), (%d, 0), (%d, %d), (0, %d)] (interpolation = "vertex")
        uniform token subdivisionScheme = "none"
        rel material:binding = </World/%s>
    }""" % (name, reach, reach, reach, reach, name)


def pattern(name, **steps):
    """A material of MaterialX, from steps with a kind and settings. The step "color" is the one
    that shows, and "<name" is what comes out of another step."""
    return """
    def Material "%s"
    {
        token outputs:mtlx:surface.connect = </World/%s/surface.outputs:out>
        def Shader "surface"
        {
            uniform token info:id = "ND_standard_surface_surfaceshader"
            color3f inputs:base_color.connect = </World/%s/color.outputs:out>
            token outputs:out
        }%s
    }""" % (name, name, name, "".join("""
        def Shader "%s"
        {
            uniform token info:id = "%s"
            %s
            color3f outputs:out
        }""" % (step, kind, "\n            ".join(
            "%s%s" % (setting, " = " + value if value[0] != "<" else ".connect = </World/%s/%s"
                      ".outputs:out>" % (name, value[1:])) for setting, value in settings.items()))
                                      for step, (kind, settings) in steps.items()))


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
        left = [name for name in os.listdir(out)  # Windows keeps a folder that is still in use
                if os.name != "nt" or not name.startswith(".convert-")]
        self.assertEqual(sorted(left), sorted(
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
        # Houdini hides its skeletons, and an older file has none of the marks of today.
        text = usd(skinned((1, 1, 1))).replace(' (prepend apiSchemas = ["SkelBindingAPI"])', "")
        text = text.replace("uniform matrix4d[] bindTransforms", """token visibility = "invisible"
            uniform token purpose = "guide"
            uniform matrix4d[] bindTransforms""")
        _, found = self.scene("older.usda", text, frames)
        for here, there in zip(found["states"], self.usd_points(self.path("plain.usda"), frames)):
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

    def test_materials_that_change_in_usd(self):
        """A plain color, a setting of the material itself, a shader of Arnold and a texture that
        slides. Blender reads the first moment of each."""
        self.write("fades/red.png", png((200, 20, 20)))
        looks = {
            "Plain": ("UsdPreviewSurface", "surface", [
                "color3f inputs:diffuseColor.timeSamples = { 1: (1, 0, 0), 11: (0, 1, 0) }",
                "float inputs:roughness.timeSamples = { 1: 0, 11: 1 }",
                "color3f inputs:emissiveColor.timeSamples = { 1: (0, 0, 0), 11: (2, 2, 0) }"]),
            "Above": ("UsdPreviewSurface", "surface", [
                "color3f inputs:diffuseColor.connect = </World/Above.inputs:tint>"]),
            "Arnold": ("arnold:standard_surface", "arnold:surface", [
                "color3f inputs:base_color = (0.8, 0.4, 0.2)",
                "float inputs:base.timeSamples = { 1: 1, 11: 0.5 }"])}
        text = "".join(shader(name, kind, settings, output) + box("On" + name, (
            "        rel material:binding = </World/%s>" % name))
                       for name, (kind, output, settings) in looks.items())
        text = text.replace('def Material "Above"\n    {', 'def Material "Above"\n    {\n        '
                            "color3f inputs:tint.timeSamples = { 1: (1, 0, 0), 11: (0, 0, 1) }")
        text += box("OnSlides", "        rel material:binding = </World/Slides>") + """
    def Material "Slides"
    {
        token outputs:surface.connect = </World/Slides/shader.outputs:surface>
        def Shader "shader"
        {
            uniform token info:id = "UsdPreviewSurface"
            color3f inputs:diffuseColor.connect = </World/Slides/tex.outputs:rgb>
            token outputs:surface
        }
        def Shader "tex"
        {
            uniform token info:id = "UsdUVTexture"
            asset inputs:file = @red.png@
            float2 inputs:st.connect = </World/Slides/place.outputs:result>
            float3 outputs:rgb
        }
        def Shader "place"
        {
            uniform token info:id = "UsdTransform2d"
            float2 inputs:in.connect = </World/Slides/st.outputs:result>
            float inputs:rotation.timeSamples = { 1: 0, 11: 90 }
            float2 inputs:scale = (2, 2)
            float2 inputs:translation.timeSamples = { 1: (0, 0), 11: (1, 3) }
            float2 outputs:result
        }
        def Shader "st"
        {
            uniform token info:id = "UsdPrimvarReader_float2"
            string inputs:varname = "st"
            float2 outputs:result
        }
    }"""
        frames = (1, 6, 11)
        report, found = self.scene("fades/fades.usda", usd(text, end=11), frames)
        self.assertEqual(report["lost"], [])
        for share, state in zip((0, 0.5, 1), found["states"]):
            colors, most = state["colors"], 1 - 0.5 * share
            for name, setting, wanted in (
                    ("Plain", "Base Color", (1 - share, share, 0)),
                    ("Plain", "Emission Color", (2 * share, 2 * share, 0)),
                    ("Above", "Base Color", (1 - share, 0, share)),
                    ("Arnold", "Base Color", (0.8 * most, 0.4 * most, 0.2 * most))):
                for here, there in zip(colors[name][setting], wanted):
                    self.assertAlmostEqual(here, there, 3, (name, setting, share))
            self.assertAlmostEqual(colors["Plain"]["Roughness"], share, 3)
            self.assertEqual(colors["Plain"]["Emission Strength"], 1)
            for here, there in zip(state["shifts"]["Slides"], (
                    share, 3 * share, math.radians(90 * share), 2, 2)):
                self.assertAlmostEqual(here, there, 3)

    def test_copies_points_and_hair_in_usd(self):
        """Copies that fly up while the box they are made of slides away, colors that change, and
        drops of which there are more later on."""
        _, found = self.scene("swarm.usda", usd("""
    def PointInstancer "Swarm"
    {
        rel prototypes = </World/Swarm/Kinds/Block>
        int[] protoIndices = [0, 0]
        point3f[] positions.timeSamples = { 1: [(0,0,0), (9,0,0)], 12: [(0,0,11), (9,0,11)] }
        def Scope "Kinds"
        {
            def Xform "Block"
            {
                double3 xformOp:translate.timeSamples = { 1: (0, 0, 0), 12: (0, 11, 0) }
                uniform token[] xformOpOrder = ["xformOp:translate"]
%s
            }
        }
    }
%s
    def Points "Drops"
    {
        point3f[] points.timeSamples = { 1: [(0,-9,0)], 7: [(0,-9,3), (1,-9,3)] }
        float[] widths = [0.5] (interpolation = "constant")
        color3f[] primvars:displayColor = [(0.1, 0.1, 0.8)]
    }
    def BasisCurves "Hair"
    {
        uniform token type = "linear"
        int[] curveVertexCounts = [2]
        point3f[] points.timeSamples = { 1: [(0,-5,0), (0,-5,1)], 12: [(0,-5,0), (4,-5,1)] }
        float[] widths = [0.2] (interpolation = "constant")
        color3f[] primvars:displayColor = [(0.8, 0.1, 0.1)]
    }""" % (box("Piece"), box("Tinted", "        color3f[] primvars:displayColor.timeSamples = "
                             "{ 1: [(1, 0, 0)], 12: [(0, 0, 1)] }"))), (1, 12))
        for step, state in zip((0, 11), found["states"]):
            corners = state["shapes"]["Piece"]
            self.assertEqual(len(corners), 16)
            for n, (low, high) in enumerate(((-1, 10), (step - 1, step + 1), (step - 1, step + 1))):
                self.assertAlmostEqual(min(corner[n] for corner in corners), low, 3)
                self.assertAlmostEqual(max(corner[n] for corner in corners), high, 3)
            self.assertEqual(state["paints"]["Tinted"][1], [1, 0, 0, 1] if not step else [0, 0, 1, 1])
            self.assertEqual(state["paints"]["Drops"][1], [0.1, 0.1, 0.8, 1])
            for here, there in zip(state["colors"][state["paints"]["Hair"][0]]["Base Color"],
                                   (0.8, 0.1, 0.1)):
                self.assertAlmostEqual(here, there, 3)

    def test_what_changes_and_hides_in_gltf(self):
        scene = json.loads(gltf("", nodes=[{"mesh": 0, "name": "Shows"}, {
            "name": "Hides", "extensions": {"KHR_node_visibility": {"visible": False}},
            "children": [2]}, {"mesh": 0, "name": "Behind"}]))
        scene["scenes"][0]["nodes"] = [0, 1]
        scene["materials"][0]["emissiveFactor"] = [0, 0, 0]
        data = struct.pack("<8f", 0, 1, 0, 0, 0, 1, 0.5, 0)
        scene["buffers"].append({"byteLength": 32, "uri": "data:application/octet-stream;base64,"
                                 + base64.b64encode(data).decode()})
        scene["bufferViews"] += [{"buffer": 1, "byteLength": 8},
                                 {"buffer": 1, "byteOffset": 8, "byteLength": 24}]
        scene["accessors"] += [{"bufferView": 2, "componentType": 5126, "count": 2,
                                "type": "SCALAR", "min": [0], "max": [1]},
                               {"bufferView": 3, "componentType": 5126, "count": 2, "type": "VEC3"}]
        scene["animations"] = [{"samplers": [{"input": 2, "output": 3}], "channels": [{
            "sampler": 0, "target": {"path": "pointer", "extensions": {"KHR_animation_pointer": {
                "pointer": "/materials/0/emissiveFactor"}}}}]}]
        scene["extensionsUsed"] = ["KHR_node_visibility", "KHR_animation_pointer"]
        _, found = self.scene("glows.gltf", json.dumps(scene), (0, 24))
        self.assertEqual(list(found["states"][0]["shapes"]), ["Shows"])
        for state, wanted in zip(found["states"], ((0, 0, 0), (1, 0.5, 0))):
            look = state["colors"]["Look"]
            self.assertEqual(look["Emission Strength"], 1)
            for here, there in zip(look["Emission Color"], wanted):
                self.assertAlmostEqual(here, there, 3)

    def test_a_part_that_does_not_follow_its_group(self):
        """Maya writes a skin like that. One stands by itself, one moves, and one is a copy."""
        group = """
    def Xform "Group%s"
    {
        double3 xformOp:translate.timeSamples = { 1: (0, 0, 0), 12: (11, 0, 0) }
        float xformOp:rotateZ = 30
        uniform token[] xformOpOrder = ["xformOp:translate", "xformOp:rotateZ"]
%s
    }"""
        still = """        double3 xformOp:translate = (0, 5, 0)
        uniform token[] xformOpOrder = ["!resetXformStack!", "xformOp:translate"]"""
        text = usd(group % ("", box("Follows") + box("Stays", still) + box("Moves", still.replace(
            " = (0, 5, 0)", ".timeSamples = { 1: (0, -5, 0), 12: (0, -5, 11) }"))) +
                   group % ("Copy", '    def "Part" (instanceable = true\n'
                                    '    references = </Kept>) {}'))
        text += '\nclass Xform "Kept"\n{%s}\n' % box("Copy", still.replace("5", "9"))
        frames = (1, 6, 12)
        _, found = self.scene("loose.usda", text, frames)
        wanted = self.usd_points(self.write("loose-own.usda", text.replace(
            "instanceable = true", "")), frames)
        self.assertEqual(sorted(wanted[0]), ["Copy", "Follows", "Moves", "Stays"])
        for here, there in zip(found["states"], wanted):
            for name, points in there.items():
                with self.subTest(name=name):
                    self.assert_same_points(here["shapes"][name], points, 0.0001)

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

    def test_smoke_in_files_of_its_own(self):
        """Every frame has its own file, and afterwards the .blend holds them all."""
        folder = self.path("smoke")
        os.makedirs(folder)
        subprocess.run([BLENDER, "-b", "--factory-startup", "-noaudio", "--python-exit-code", "3",
                        "--python-expr", SMOKE, "--", folder], check=True, capture_output=True,
                       timeout=300)
        part = """
        def OpenVDBAsset "%s"
        {
            token fieldName = "%s"
            int fieldIndex = %d
            asset filePath%s
        }"""
        row = ".timeSamples = { 1: @smoke.1001.vdb@, 2: @smoke.1002.vdb@, 4: @smoke.1003.vdb@ }"
        cloud = """
    def Volume "%s"
    {
        rel field:density = </World/%s/Thick>
        %s
    }"""
        text = usd(cloud % ("Smoke", "Smoke", "rel field:flame = </World/Smoke/Glow>" + part % (
            "Thick", "density", 1, row) + part % ("Glow", "flame", 0, row)) + cloud % (
                "Gone", "Gone", part % ("Thick", "density", 0, " = @gone.vdb@")) + cloud % (
                "Later", "Later", part % ("Thick", "density", 1, " = @smoke.1003.vdb@") + """
        token visibility.timeSamples = { 1: "invisible", 2: "inherited" }"""), end=4)
        report, found = self.scene("smoke/moves.usda", text, (1, 2, 3, 4))
        self.assertEqual((report["frame_start"], report["frame_end"]), (1, 4))
        self.assertIn("the look of gray smoke and fire for 2 clouds", report["added"])
        self.assertIn("1 cloud (Gone)", report["lost"])
        self.assertEqual({os.path.basename(f["path"]): f["exists"] for f in report["files"]}, {
            "smoke.1001.vdb": True, "smoke.1002.vdb": True, "smoke.1003.vdb": True,
            "gone.vdb": False})
        tops = []
        for state in found["states"]:
            kinds, top, paint = state["clouds"]["Smoke"]
            self.assertEqual((kinds, paint), (["density", "flame"], ["Smoke"]))
            tops.append(top)
        self.assertEqual(["Later" in state["clouds"] for state in found["states"]],
                         [False, True, True, True])
        self.assertGreater(found["states"][1]["clouds"]["Later"][1], 6)
        self.assertEqual(tops[1], tops[2])  # frame 3 has no file of its own
        self.assertTrue(tops[0] < tops[1] < tops[3], tops)
        self.assertGreater(tops[3], 6)

        still = cloud % ("Smoke", "Smoke", part % ("Thick", "density", 1, " = @smoke.1003.vdb@"))
        for name, text in (("a film", usd(still)), ("no time", usd(still).replace(
                "startTimeCode = 1\n", "").replace("endTimeCode = 12\n", ""))):
            with self.subTest(name=name):
                report, found = self.scene("smoke/%s.usda" % name, text)
                self.assertEqual(report["frame_start"], report["frame_end"])
                self.assertGreater(found["states"][0]["clouds"]["Smoke"][1], 6)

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
        for frame, state in zip((0, 4, 8, 12, 24), found["states"]):
            paint, share = state["colors"]["Paint"], frame / 24
            for here, there in zip(paint["Base Color"], (0.8 - 0.6 * share, 0.1 + 0.8 * share, 0.1)):
                self.assertAlmostEqual(here, there, 3)
            self.assertAlmostEqual(paint["Alpha"], 1 - 0.5 * share, 3)
            self.assertAlmostEqual(paint["Roughness"], 0.374, 3)  # a highlight, and no mirror
        self.assertIn("Far_LOD0", found["objects"])
        for name in ("Far_LOD1", "Shut", "Behind"):
            self.assertNotIn(name, found["objects"])
        for state in found["states"]:  # it stands at (0, -5, 1) meters, and looks at the big box
            box = state["shapes"]["Big"]
            way = [sum(point[n] for point in box) / len(box) - place
                   for n, place in enumerate((0, -5, 1))]
            for here, there in zip(state["looks"], way):
                self.assertAlmostEqual(here, there / math.hypot(*way), 3)
        _, found = self.scene("zooms.fbx", fbx(view=True), (0, 12, 24))
        for state, view in zip(found["states"], (40, 30, 20)):
            self.assertAlmostEqual(state["lens"], 2 * math.tan(math.radians(view / 2)), 3)

    def test_a_wheel_with_two_keys_in_fbx(self):
        """A key holds a position, and after a full turn that is the one of the start. The shortest
        way between the two is then no turn at all, and after 270 degrees it is 90 degrees back."""
        for turn, shortest in (90, 90), (180, 180), (270, -90), (360, 0), (720, 0):
            with self.subTest(turn=turn):
                self.assertEqual(180 - (180 - turn) % 360, shortest)
                _, found = self.scene("wheel-%d.fbx" % turn, fbx(few=turn), range(25))
                corners = found["states"][0]["shapes"]["Big"]
                for frame, state in enumerate(found["states"]):  # the film makes the whole turn
                    angle = math.radians(turn * frame / 24)
                    self.assert_same_points(state["shapes"]["Big"], [
                        (x * math.cos(angle) - y * math.sin(angle) + 0.025 * frame,
                         x * math.sin(angle) + y * math.cos(angle), z) for x, y, z in corners], 1e-4)

    def test_movement_with_few_keys_in_fbx(self):
        """Some programs only look at the keys. A wheel with a key for each full turn stands still
        then, and what starts slowly goes at one speed. The keys that the converter adds stand
        in another place in the binary form, and there the newest files count in larger numbers."""
        text, frames = fbx(few=720), (0, 3, 6, 11, 12, 18, 24)
        for name, data in (("text", text), ("binary", binary(text)), ("new", binary(text, 7500))):
            with self.subTest(name=name):
                report, found = self.scene("few-%s.fbx" % name, data, frames)
                self.assertEqual(report["program"], "3ds Max")
                first = found["states"][0]["shapes"]["Big"]
                for frame, state in zip(frames, found["states"]):
                    turn = math.radians(30 * frame)
                    self.assert_same_points(state["shapes"]["Big"], [
                        (x * math.cos(turn) - y * math.sin(turn) + 0.025 * frame,
                         x * math.sin(turn) + y * math.cos(turn), z) for x, y, z in first], 1e-4)
                    box, share = state["shapes"]["Few"], frame / 24
                    lean = {0: 0, 3: 0.15625, 6: 1.25, 11: 7.70255, 12: 10, 18: 58.75, 24: 100}
                    for n, wanted in enumerate((1.2 + 3 * share ** 2 - 2 * share ** 3,
                                                -1.0 * (frame >= 12), 0.2 + lean[frame] / 100)):
                        self.assertAlmostEqual(sum(point[n] for point in box) / 8, wanted, 3)

    def test_bones_with_few_keys_in_usd(self):
        """However large a turn is, a bone makes it at one speed from key to key."""
        angles = {frame: 0.3 + 0.25 * (frame - 1) for frame in range(1, 13)}
        frames = (1, 3, 5, 9, 12)
        many = self.write("many.usda", usd(skinned((1, 1, 1), moves=angles)))
        _, found = self.scene("few.usda", usd(skinned((1, 1, 1), moves={
            frame: angles[frame] for frame in (1, 12)})), frames)
        for here, there in zip(found["states"], self.usd_points(many, frames)):
            self.assert_same_points(here["shapes"]["Skin"], there["Skin"], 1e-3)

    def test_movement_with_few_keys_in_gltf(self):
        """A turn of 160 degrees from key to key goes at one speed, and a curve bends as it says."""
        turns = [part for angle in (0, 160, 320) for part in (
            0, math.sin(math.radians(angle / 2)), 0, math.cos(math.radians(angle / 2)))]
        bends = [0, 0, 0, 1, 0, 0, 0, 3, 0, 0, -2, 0, 2, 1, 0, 0, 0, 0]  # in, place, out; two keys
        lists = [("SCALAR", [0, 0.5, 1]), ("VEC4", turns), ("SCALAR", [0, 1]), ("VEC3", bends)]
        scene = json.loads(gltf(None))
        for kind, numbers in lists:
            data = struct.pack("<%df" % len(numbers), *numbers)
            scene["buffers"].append({"byteLength": len(data), "uri": (
                "data:application/octet-stream;base64," + base64.b64encode(data).decode())})
            scene["bufferViews"].append({"buffer": len(scene["buffers"]) - 1,
                                         "byteLength": len(data)})
            scene["accessors"].append({
                "bufferView": len(scene["bufferViews"]) - 1, "componentType": 5126, "type": kind,
                "count": len(numbers) // {"SCALAR": 1, "VEC3": 3, "VEC4": 4}[kind],
                **({"min": [min(numbers)], "max": [max(numbers)]} if kind == "SCALAR" else {})})
        scene["animations"] = [{"samplers": [
            {"input": 2, "output": 3}, {"input": 4, "output": 5, "interpolation": "CUBICSPLINE"}],
            "channels": [{"sampler": 0, "target": {"node": 0, "path": "rotation"}},
                         {"sampler": 1, "target": {"node": 0, "path": "translation"}}]}]
        frames = (0, 3, 6, 12, 15, 24)
        _, found = self.scene("few.gltf", json.dumps(scene), frames)
        for frame, state in zip(frames, found["states"]):
            x, angle = frame / 24, math.radians(320 * frame / 24)
            place = [(2 * x ** 3 - 3 * x ** 2 + 1) * a + (3 * x ** 2 - 2 * x ** 3) * b
                     + (x ** 3 - 2 * x ** 2 + x) * c + (x ** 3 - x ** 2) * d
                     for a, b, c, d in ((1, 2, 0, 0), (0, 1, 3, -2), (0, 0, 0, 0))]
            points = state["shapes"][next(iter(state["shapes"]))]
            for point, (right, high) in zip(points, ((0, 0), (1, 0), (0, 1))):
                self.assert_same_points([point], [(
                    place[0] + right * math.cos(angle), right * math.sin(angle), place[1] + high)],
                    1e-3)

    def test_a_skin_on_the_top_of_its_skeleton(self):
        """For Blender the top is not a bone, so half of this skin would hang on nothing."""
        _, found = self.scene("top.fbx", binary(fbx(top=True)), (0, 12, 24))
        first = found["states"][0]["shapes"]["Skin"]
        self.assertGreater(len(found["states"][0]["shapes"]["Round"]), 8)  # made round, no skin
        for frame, state in zip((0, 12, 24), found["states"]):
            self.assert_same_points(state["shapes"]["Skin"], [
                (x + 0.0125 * frame, y, z) for x, y, z in first], 1e-4)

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
                    "color3f inputs:transmission_color = (0.2, 0.3, 0.9)",
                    "float inputs:transmission = 1"],
                "mtlx:surface") + shader(
                "Pxr", "PxrSurface", ["color3f inputs:diffuseColor = (0.3, 0.6, 0.9)"],
                "ri:surface") + """
    def Material "Unreal"
    {
        token outputs:unreal:surface.connect = </World/Unreal/asset.outputs:out>
        def Shader "asset"
        {
            uniform token info:implementationSource = "sourceAsset"
            uniform asset info:unreal:sourceAsset = @/Game/Looks/M_Wood.M_Wood@
            token outputs:out
        }
    }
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
        self.assertEqual([os.path.basename(f["path"]) for f in report["files"] if not f["exists"]],
                         ["wood.png"])  # and not the name that Unreal gives to a material
        self.assertEqual(found["pictures"], ["red.png"])
        self.assertEqual(report["lost"], [
            "texture wood.png of material Lost, with a plain color in its place"])
        for maker in ("Arnold", "V-Ray", "MaterialX", "RenderMan"):
            self.assertTrue(any("made for %s" % maker in note for note in report["notes"]), maker)

    def bake(self, blend):
        """The colors on each square of a scene, row by row from below."""
        out = os.path.join(tempfile.mkdtemp(dir=self.dir), "colors.json")
        subprocess.run([BLENDER, "-b", "--factory-startup", "-noaudio", "--python-exit-code", "3",
                        blend, "--python-expr", BAKE, "--", out],
                       check=True, capture_output=True, timeout=300)
        with open(out) as f:
            return json.load(f)

    def test_patterns_of_materialx(self):
        """A pattern is computed again in Blender, and gives the same colors."""
        red, blue = (0.9, 0.2, 0.1), (0.1, 0.3, 0.8)
        two = {"color3f inputs:color1": str(red), "color3f inputs:color2": str(blue)}
        text = usd("".join(map(flat, ("Checks", "Ramp", "Noise", "Turn"))) + pattern(
            "Checks", color=("ND_checkerboard_color3", dict(
                two, **{"float2 inputs:uvtiling": "(4, 2)"}))) + pattern(
            "Ramp", color=("ND_mix_color3", {
                "color3f inputs:bg": str(red), "color3f inputs:fg": str(blue),
                "float inputs:mix": "<part"}), part=("ND_smoothstep_float", {
                    "float inputs:in": "<across", "float inputs:low": "0.25",
                    "float inputs:high": "0.75"}), across=("ND_extract_vector2", {
                        "float2 inputs:in": "<place", "int inputs:index": "0"}),
            place=("ND_texcoord_vector2", {})) + pattern(
            "Noise", color=("ND_combine3_color3", {"float inputs:in1": "<noise"}), noise=(
                "ND_noise3d_float", {"float inputs:amplitude": "0.5", "float inputs:pivot": "0.5",
                                     "float3 inputs:position": "<large"}), large=(
                "ND_multiply_vector3FA", {"float3 inputs:in1": "<place", "float inputs:in2": "4"}),
            place=("ND_position_vector3", {})) + pattern(
            "Turn", color=("ND_ramplr_color3", {
                "color3f inputs:valuel": str(red), "color3f inputs:valuer": str(blue),
                "float2 inputs:texcoord": "<turned"}), turned=("ND_place2d_vector2", {
                    "float2 inputs:pivot": "(0.5, 0.5)", "float inputs:rotate": "90",
                    "float2 inputs:texcoord": "<place"}), place=("ND_texcoord_vector2", {})), end=1)
        report, _ = self.scene("patterns.usda", text)
        self.assertEqual(report["lost"], [])
        found = self.bake(report["scene_file"])

        def between(share):
            return [a * (1 - share) + b * share for a, b in zip(red, blue)]

        for y in range(8):
            for x in range(8):
                across, up = (x + 0.5) / 8, (y + 0.5) / 8
                share = min(1, max(0, (across - 0.25) / 0.5))
                wanted = {"FlatChecks": between((x // 2 + y // 4 + 1) % 2),
                          "FlatRamp": between(share * share * (3 - 2 * share)),
                          "FlatTurn": between(up)}
                for name, color in wanted.items():
                    for here, there in zip(found[name][y][x], color):
                        self.assertAlmostEqual(here, there, 2, "%s at %d, %d" % (name, x, y))
        # The noise of MaterialX in three of these places, worked out by hand from its own rules.
        for (x, y), wanted in NOISE.items():
            self.assertAlmostEqual(found["FlatNoise"][y][x][0], wanted, 2)

    def test_relief_and_varnish_from_houdini(self):
        """A bump from Houdini has a height in the units of the scene, and a varnish of its own.
        EEVEE only mirrors what is in the way of a lamp when it is told to."""
        text = usd("\n    def HoudiniLayerInfo \"HoudiniLayerInfo\" {}" + flat("Wood") + pattern(
            "Wood", color=("ND_constant_color3", {"color3f inputs:value": "(0.5, 0.2, 0.1)"}),
            grain=("ND_noise3d_float", {"float inputs:amplitude": "0.002"}),
            low=("ND_bump_vector3", {"float inputs:height": "<grain", "float inputs:scale": "3"}),
            high=("ND_bump_vector3", {"float inputs:height": "<grain"})).replace(
                "            token outputs:out", """            vector3f inputs:normal.connect = </World/Wood/low.outputs:out>
            vector3f inputs:coat_normal.connect = </World/Wood/high.outputs:out>
            float inputs:coat = 0.5
            color3f inputs:coat_color = (0.9, 0.6, 0.3)
            token outputs:out""", 1), end=1)
        for name, unit in (("meters", 1), ("centimeters", 0.01)):
            with self.subTest(name=name):
                _, found = self.scene(name + ".usda", text.replace(
                    "metersPerUnit = 1", "metersPerUnit = %g" % unit))
                state = found["states"][0]
                self.assertEqual(state["relief"]["Wood"], {"Normal": 3 * unit, "Coat Normal": unit})
                self.assertTrue(found["mirrors"])
                for here, there in zip(state["colors"]["Wood"]["Coat Tint"], (0.9, 0.6, 0.3)):
                    self.assertAlmostEqual(here, there, 4)

    def test_textures_in_tiles(self):
        """A texture in tiles comes along with all of them, also when a file names only the first.
        A tile that is not there is gray."""
        colors = {1001: (200, 40, 40), 1002: (40, 160, 60), 1011: (50, 60, 200)}
        for number, color in colors.items():
            self.write("tiles/wall.%d.png" % number, png(color))
        self.write("tiles/wall.mtl", "newmtl wall\nmap_Kd wall.1001.png\n")
        square = "v 0 0 0\nv 1 0 0\nv 1 0 1\nv 0 0 1\nv 2 0 0\nv 2 0 1\nvt 0 0\nvt 1 0\nvt 1 1\n" \
                 "vt 0 1\nvt 2 0\nvt 2 1\n"
        text = usd(flat("Wall", 2) + flat("Mixed") + pattern("Mixed", color=(
            "ND_multiply_color3FA", {"color3f inputs:in1": "<wall", "float inputs:in2": "0.5"}),
            wall=("ND_image_color3", {"asset inputs:file": "@wall.<UDIM>.png@"})) + """
    def Material "Wall"
    {
        token outputs:surface.connect = </World/Wall/shader.outputs:surface>
        def Shader "shader"
        {
            uniform token info:id = "UsdPreviewSurface"
            color3f inputs:diffuseColor.connect = </World/Wall/tex.outputs:rgb>
            token outputs:surface
        }
        def Shader "tex"
        {
            uniform token info:id = "UsdUVTexture"
            asset inputs:file = @wall.<UDIM>.png@
            float3 outputs:rgb
        }
    }""", end=1).replace("int[] faceVertexCounts = [4]", "int[] faceVertexCounts = [4, 4]", 1).replace(
            "[0, 1, 2, 3]", "[0, 1, 2, 3, 4, 5, 6, 7]", 1).replace(
            "(0, 1, 0)]", "(0, 1, 0), (1, 1, 0), (2, 1, 0), (2, 2, 0), (1, 2, 0)]", 1).replace(
            "[(0, 0), (2, 0), (2, 2), (0, 2)]", "[(0, 0), (1, 0), (1, 1), (0, 1), (1, 1), (2, 1),"
            " (2, 2), (1, 2)]", 1)
        for name, data, tiles, lost in (
                ("tiles/wall.obj", "mtllib wall.mtl\n" + square + "usemtl wall\nf 1/1 2/2 3/3 4/4\n"
                 "f 2/2 5/5 6/6 3/3\n", [1001, 1002, 1011], []),
                ("tiles/wall.usda", text, [1001, 1002, 1011, 1012], [
                    "1 tile of texture wall.<UDIM>.png, with plain gray in its place"])):
            with self.subTest(name=name):
                report, found = self.scene(name, data)
                self.assertEqual(report["lost"], lost)
                self.assertIn(tiles, found["tiles"].values())

    def test_light_of_the_sky(self):
        self.write("sky/sky.png", png((90, 120, 200)))
        for name, line in (("sky", "asset inputs:texture:file = @sky.png@"), ("plain", "")):
            with self.subTest(name=name):
                report, found = self.scene("sky/%s.usda" % name, usd(box() + """
    def DomeLight "Sky"
    {
        float inputs:intensity = 6
        float inputs:exposure = -2
        %s
    }""" % line, end=1))
                self.assertEqual(found["states"][0]["sky"][0], 1.5)
                self.assertEqual("ShaderNodeTexEnvironment" in found["world"], name == "sky")
                self.assertFalse(any("light" in text for text in report["added"]), report["added"])

    def test_a_sky_that_turns_and_fades(self):
        """Halfway it shows the same as a sky that stands still in that place."""
        self.write("sky/sky.png", png((90, 120, 200)))
        looks = {}
        for name, turn, light in (
                ("turning", ".timeSamples = { 1: (0, 0, 0), 11: (20, 70, 35) }",
                 ".timeSamples = { 1: 1, 11: 4 }"), ("still", " = (10, 35, 17.5)", " = 2.5")):
            report, found = self.scene("sky/%s.usda" % name, usd(box() + """
    def DomeLight "Sky"
    {
        float inputs:intensity%s
        asset inputs:texture:file = @sky.png@
        float3 xformOp:rotateXYZ%s
        uniform token[] xformOpOrder = ["xformOp:rotateXYZ"]
    }""" % (light, turn), end=11), (1, 6, 11))
            self.assertEqual(report["frame_end"], 11 if name == "turning" else 1)
            looks[name] = [sorted(state["sky"], key=str) for state in found["states"]]
        self.assertEqual(len(looks["still"][0]), 2)
        for here, there in zip(looks["turning"][1], looks["still"][1]):
            for a, b in zip(*(one if isinstance(one, list) else [one] for one in (here, there))):
                self.assertAlmostEqual(a, b, 3)
        self.assertNotEqual(looks["turning"][0], looks["turning"][2])

    def test_colors_of_another_space(self):
        """Houdini and others can work in ACEScg. A color says so, or the whole scene, or else the
        color card in it."""
        card = [int(part, 16) / 255 for part in re.findall("..", (
            "735244c29682627a9d576c438580b167bdaad67e2c505ba6c15a635e3c6c9dbc40e0a32e383d96469449"
            "af363ce7c71fbb56950885a1f3f3f2c8c8c8a0a0a07a7a79555555343434"))]
        card = [part / 12.92 if part <= 0.04045 else ((part + 0.055) / 1.055) ** 2.4
                for part in card]
        card = list(zip(card[::3], card[1::3], card[2::3]))
        wide = [[sum(a * b for a, b in zip(row, color)) for row in (
            (0.61309740, 0.33952315, 0.04737945), (0.07019372, 0.91635388, 0.01345240),
            (0.02061560, 0.10956977, 0.86981463))] for color in card]

        def sheet(colors):
            return """
    def Mesh "Card"
    {
        int[] faceVertexCounts = [%s]
        int[] faceVertexIndices = %s
        point3f[] points = %s
        color3f[] primvars:displayColor = %s (interpolation = "uniform")
    }""" % (", ".join(["3"] * 24), list(range(72)), [
                (3 + n + k % 2, 0, k // 2) for n in range(24) for k in range(3)],
                [tuple(round(part, 6) for part in color) for color in colors])

        look = """
    def Material "Look"
    {
        token outputs:surface.connect = </World/Look/shader.outputs:surface>
        def Shader "shader"
        {
            uniform token info:id = "UsdPreviewSurface"
            color3f inputs:diffuseColor = (0.2, 0.4, 0.1)%s
            token outputs:surface
        }
    }"""
        film = """
    def RenderSettings "Settings"
    {
        uniform token renderingColorSpace = "%s"
    }"""
        same, changed = (0.2, 0.4, 0.1), (0.08397, 0.42922, 0.05891)
        for name, more, wanted, said in (
                ("said", look % ' (colorSpace = "lin_ap1_scene")', changed, False),
                ("screen", look % ' (colorSpace = "srgb_texture")', (0.03310, 0.13287, 0.01002),
                 False),
                ("plain", look % ' (colorSpace = "lin_rec709")' + film % "ACEScg", same, True),
                ("whole", look % "" + film % "ACEScg", changed, True),
                ("card", look % "" + sheet(wide), changed, True),
                ("other card", look % "" + sheet(card), same, False)):
            with self.subTest(name=name):
                report, found = self.scene(name + ".usda", usd(
                    box("Box", "        rel material:binding = </World/Look>") + more, end=1))
                for here, there in zip(found["states"][0]["colors"]["Look"]["Base Color"], wanted):
                    self.assertAlmostEqual(here, there, 3)
                self.assertEqual(any("ACEScg" in text for text in report["notes"]), said)
                self.assertEqual(found["view"], "ACES 1.3" if said else "Khronos PBR Neutral")

    def test_a_lamp_with_a_color(self):
        """Blue light looks dark, and it is as much light as white light."""
        lamps = []
        for name, color in (("white", "1, 1, 1"), ("blue", "0.02, 0.02, 1")):
            _, found = self.scene(name + ".usda", usd(box() + """
    def DistantLight "Sun"
    {
        color3f inputs:color = (%s)
        float inputs:intensity = 900
        double3 xformOp:rotateXYZ = (50, 0, 30)
        uniform token[] xformOpOrder = ["xformOp:rotateXYZ"]
    }""" % color, end=1))
            lamps.append(found["states"][0]["lamps"]["Sun"][0])
        self.assertLess(abs(lamps[0] / lamps[1] - 1), 0.1, lamps)

    def test_a_flat_lamp_that_grows(self):
        """Each part of its surface gives light, so six times the surface is six times the light.
        EEVEE leaves out a lamp that is weak for its distance, unless it is told not to."""
        _, found = self.scene("flat.usda", usd(box() + """
    def RectLight "Lamp"
    {
        float inputs:intensity = 3
        float inputs:height = 0.5
        double3 xformOp:translate = (0, 0, 4)
        float3 xformOp:scale.timeSamples = { 1: (2, 1, 1), 12: (4, 3, 1) }
        uniform token[] xformOpOrder = ["xformOp:translate", "xformOp:scale"]
    }
"""), (1, 12))
        first, last = (state["lamps"]["Lamp"][0] for state in found["states"])
        self.assertAlmostEqual(last / first, 6, 3)
        self.assertLess(found["faint"], 2e-4)

    def test_a_part_that_is_not_there(self):
        """The rest of the scene still comes, and the report names the part."""
        parts = '\n    def "Tree" (references = @parts/tree.usda@) {}'
        report, found = self.scene("alone.usda", usd(box() + parts, end=1))
        self.assertEqual(list(found["states"][0]["shapes"]), ["Box"])
        self.assertTrue(any("tree.usda" in text for text in report["lost"]), report["lost"])
        report, found = self.scene("sky/lost.usda", usd(box() + """
    def DomeLight "Sky"
    {
        asset inputs:texture:file = @elsewhere/sunset.exr@
    }""", end=1))
        self.assertTrue(any("sunset.exr" in text for text in report["lost"]), report["lost"])
        self.assertEqual(report["counts"]["missing_images"], 1)

    def test_a_camera_close_to_a_wall(self):
        """The wall fills the picture, and all of its corners are outside it."""
        for turn, wanted in ((0, True), (180, False)):
            with self.subTest(turn=turn):
                report = self.convert(self.write("near.usda", usd(box() + """
    def Camera "Near"
    {
        double3 xformOp:translate = (0, 0, 1.5)
        double3 xformOp:rotateXYZ = (%d, 0, 0)
        uniform token[] xformOpOrder = ["xformOp:translate", "xformOp:rotateXYZ"]
    }""" % turn, end=1)))
                self.assertEqual(report["camera"] == "Near", wanted)
                self.assertEqual(any("looks past it" in text for text in report["added"]),
                                 not wanted)

    def test_a_figure_on_one_plane(self):
        """The plane is a floor, so the camera looks at the figure and not at the plane."""
        plane = """
    def Mesh "Plane"
    {
        int[] faceVertexCounts = [4]
        int[] faceVertexIndices = [0, 1, 2, 3]
        point3f[] points = [(-3, -3, -1), (3, -3, -1), (3, 3, -1), (-3, 3, -1)]
    }"""
        far = []
        for text in (box(), box() + plane):
            _, found = self.scene("figure.usda", usd(text, end=1))
            far.append(found["states"][0]["far"])
        self.assertLess(abs(far[1] / far[0] - 1), 0.02, far)

    def test_a_hand_that_is_up_for_a_moment(self):
        """The camera looks at a few frames. What reaches farther between two of them counts too,
        so that it gets the same room as something that stays up."""
        far = []
        for name, moments in ("wave", "87: 0, 88: 0, 90: 4, 92: 0"), ("up", "1: 4"):
            moments = re.sub(r": (\d)", r": (0, 0, \1)", moments)
            _, found = self.scene(name + ".usda", usd(box() + box("Hand", """
        double3 xformOp:translate.timeSamples = { %s }
        uniform token[] xformOpOrder = ["xformOp:translate"]""" % moments), end=100), (90,))
            far.append(found["states"][0]["far"])
        self.assertAlmostEqual(*far, delta=far[1] * 0.03)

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
        _, found = self.scene("no-height.usda", usd(box() + cameras.replace("= 24", "= 0"), end=1))
        self.assertEqual(found["size"], [1920, 1080])  # as Cinema 4D writes it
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
        # A download often has the model in one folder, and its textures in the one beside it.
        self.write("download/Textures/wood.png", png((120, 80, 40)))
        self.write("download/source/box.mtl", files["box0.mtl"].replace(paths[0], "C:\\w\\wood.png"))
        beside = self.write("download/source/box.obj", files["box0.obj"].replace("box0", "box"))
        for outside, wanted in ((True, 1), (False, 0)):
            self.assertEqual(self.convert(beside, outside=outside)["counts"]["images"], wanted)

    def test_a_folder_with_textures(self):
        """It is searched before the folder of the file. A path that is right goes before both."""
        stock = self.write("stock/deep/wood.png", png((120, 80, 40)))
        for name, own in ("right", "maps/wood.png"), ("moved", "old/wood.png"), ("gone", None):
            scene = self.write(name + "/box.gltf", gltf("maps/wood.png"))
            own = own and self.write(name + "/" + own, png((40, 80, 120)))
            for textures in (None, self.path("stock")):
                with self.subTest(name=name, textures=textures):
                    report = self.convert(scene, outside=True, textures=textures)
                    wanted = own if name == "right" or not textures else stock
                    self.assertEqual([(os.path.realpath(f["path"]) if f["exists"] else f["path"])
                                      for f in report["files"]],
                                     [os.path.realpath(wanted) if wanted else "wood.png"])
                    self.assertEqual("searched" in report, not wanted)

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
            "scene.ma": b"//Maya ASCII " * 9, "scene.max": b"\xd0\xcf\x11\xe0" * 9,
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
        for name in ("scene.ma", "scene.max"):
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


def binary(text, version=7400):
    """The same FBX file in its binary form."""
    lines = iter([line.strip() for line in text.splitlines()])
    form = "<QQQB" if version >= 7500 else "<IIIB"
    head, lists = struct.calcsize(form), {
        "KeyTime": "q", "KeyValueFloat": "f", "KeyAttrDataFloat": "f", "PolygonVertexIndex": "i",
        "KeyAttrFlags": "i", "KeyAttrRefCount": "i", "Indexes": "i"}

    def value(part):
        if part.startswith('"'):
            part = "\0\1".join(reversed(part[1:-1].split("::"))).encode()
            return b"S" + struct.pack("<I", len(part)) + part
        whole = re.fullmatch(r"-?\d+", part)
        return struct.pack("<cq", b"L", int(part)) if whole else struct.pack(
            "<cd", b"D", float(part))

    def entries(place):
        found = b""
        for line in lines:
            if line == "}":
                break
            name, colon, rest = line.partition(":")
            if not colon or line.startswith(";"):
                continue
            opens, rest = rest.endswith("{"), rest.strip("{ ")
            if rest.startswith("*"):
                numbers, kind = next(lines)[3:].split(","), lists.get(name, "d")
                next(lines)
                opens, count, values = False, 1, struct.pack(
                    "<cIII%d%s" % (len(numbers), kind), kind.replace("q", "l").encode(),
                    len(numbers), 0, len(numbers) * struct.calcsize(kind),
                    *[float(number) if kind in "fd" else int(number) for number in numbers])
            else:
                parts = re.findall(r'"[^"]*"|[^\s,]+', rest)
                count, values = len(parts), b"".join(map(value, parts))
            start = place + len(found) + head + len(name) + len(values)
            inside = entries(start) + bytes(head) if opens else b""
            found += struct.pack(form, start + len(inside), count, len(values), len(name)) + (
                name.encode() + values + inside)
        return found

    return b"Kaydara FBX Binary  \0\x1a\0" + struct.pack("<I", version) + entries(27) + bytes(head)


def fbx(view=False, few=0, top=False):
    """A small FBX file in its text form, as Maya and 3ds Max write it: two boxes, a hidden box with
    another one on it, a lamp that fades, a camera with a target, and a shape in three levels of
    detail. A camera that says how much it sees, movement with few keys, and a skin that hangs on
    the top of a skeleton come with it on request."""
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

    def shape(number, name, size, place, parent=0, *more, smooth=0):
        points = ",".join(str(part * size / 2) for corner in corners for part in corner)
        add(number + 1, "Geometry", "Mesh", ("Geometry", name), (
            "\t\tVertices: *24 {\n\t\t\ta: %s\n\t\t}\n\t\tPolygonVertexIndex: *24 {\n\t\t\ta: %s\n"
            "\t\t}\n\t\tGeometryVersion: 124\n\t\tSmoothness: %d\n\t\tPreviewDivisionLevels: 1\n"
            "\t\tRenderDivisionLevels: 1" % (points, index, smooth)))
        model(number, name, "Mesh", place, parent, *more)
        links.append('"OO",%d,%d' % (number + 1, number))
        links.append('"OO",90,%d' % number)

    def change(number, owner, setting, parts, *how):
        how = how or (4,)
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
                    ",".join(str(value) for _, value in keys), how[n % len(how)], len(keys))))
            links.append('"OP",%d,%d, "d|%s"' % (number + n + 1, number, part))

    add(80, "AnimationStack", "", ("AnimStack", "Take 001"), settings(
        '"LocalStop", "KTime", "Time", "",%d' % (24 * tick)))
    add(81, "AnimationLayer", "", ("AnimLayer", "Base"), "")
    links.append('"OO",81,80')
    add(90, "Material", "", ("Material", "Paint"), "\t\tVersion: 102\n\t\tShadingModel: \"phong\""
        "\n" + settings('"DiffuseColor", "Color", "", "A",0.8,0.1,0.1',
                        '"ShininessExponent", "Number", "", "A",100'))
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
        '"FocalLength", "Number", "", "A",35', '"FieldOfView", "FieldOfView", "", "A",40',
        '"ApertureMode", "enum", "", "",%d' % (1 if view else 3)) + '\n\t\tTypeFlags: "Camera"')
    model(220, "Shot.Target", "Null", (0, 50, 0))
    links += ['"OO",201,200', '"OO",211,210', '"OP",220,210, "LookAtProperty"']
    slide = [(0, 0), (24, 60)]
    change(300, 100, "Lcl Translation", {"X": slide, "Y": [(0, 50), (24, 50)], "Z": [(0, 0)]})
    change(310, 220, "Lcl Translation", {"X": slide, "Y": [(0, 50), (24, 50)], "Z": [(0, 0)]})
    change(320, 110, "Visibility", {"Visibility": [(0, 1), (8, 0), (16, 1)]}, 2)
    change(330, 201, "Intensity", {"Intensity": [(0, 100), (12, 20), (24, 100)]})
    change(340, 201, "Color", {"X": [(0, 1)], "Y": [(0, 1), (24, 0.5)], "Z": [(0, 1), (24, 0.2)]})
    change(350, 90, "DiffuseColor", {"X": [(0, 0.8), (24, 0.2)], "Y": [(0, 0.1), (24, 0.9)]})
    change(360, 90, "TransparencyFactor", {"TransparencyFactor": [(0, 0), (24, 0.5)]})
    if view:
        change(370, 211, "FieldOfView", {"FieldOfView": [(0, 40), (24, 20)]})
    if few:  # a turn of so many degrees; slow at both ends, bent by itself, and held
        change(380, 100, "Lcl Rotation", {"X": [(0, 0)], "Y": [(0, 0), (24, few)], "Z": [(0, 0)]})
        shape(400, "Few", 40, (120, 20, 0))
        change(410, 400, "Lcl Translation", {
            "X": [(0, 120), (24, 220)], "Y": [(0, 20), (12, 30), (24, 120)],
            "Z": [(0, 0), (12, 100), (24, 100)]}, 0x408, 0x6108, 2)
    if top:
        model(500, "Top", "Null", (0, 0, 0))
        model(510, "Bone", "LimbNode", (0, 0, 0), 500)
        add(511, "NodeAttribute", "LimbNode", ("NodeAttribute", "Bone"),
            '\t\tTypeFlags: "Skeleton"')
        shape(520, "Skin", 40, (0, 0, 0))
        shape(560, "Round", 40, (0, 0, 90), smooth=2)
        add(530, "Deformer", "Skin", ("Deformer", ""), "\t\tVersion: 101")
        links += ['"OO",511,510', '"OO",530,521']
        for number, bone in ((531, 500), (532, 510)):
            same = ",".join(str(float(n % 5 == 0)) for n in range(16))
            add(number, "Deformer", "Cluster", ("SubDeformer", ""), "\t\tVersion: 100" + "".join(
                "\n\t\t%s: *%d {\n\t\t\ta: %s\n\t\t}" % (name, numbers.count(",") + 1, numbers)
                for name, numbers in (
                    ("Indexes", "0,1,2,3,4,5,6,7"), ("Weights", "0.5" + 7 * ",0.5"),
                    ("Transform", same), ("TransformLink", same))))
            links += ['"OO",%d,530' % number, '"OO",%d,%d' % (bone, number)]
        change(540, 510, "Lcl Translation", {"X": slide})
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
NOISE = {(1, 2): 0.3939, (4, 4): 0.4505, (6, 1): 0.6745}


if __name__ == "__main__":
    unittest.main()
