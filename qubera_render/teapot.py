# SPDX-FileCopyrightText: 2026 Qubera
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Inside Blender: build a scene to try, a gold teapot that turns around once.

blender -b --factory-startup --python teapot.py -- OUT.blend [options]

The ending of OUT chooses the kind of file: .blend, .usdz, .fbx, .glb or .abc. Options:
  --frames N        length of the film (default 24)
  --samples N       Cycles samples (default 32)
  --resolution WxH  size of the pictures (default 640x360)
  --engine ID       save the scene with this engine id; an id that Blender does not know
                    (such as octane) is registered as an empty engine just to save the file
  --missing         also use a texture file that does not exist
"""

import argparse
import math
import os
import sys
import tempfile

import bpy
import numpy as np
from mathutils import Vector

GOLD = (0.96, 0.66, 0.26)
GROUND, DOTS = (0.96, 0.94, 0.865), (0.83, 0.71, 0.47)

# The Utah teapot, measured by Martin Newell from his own teapot in 1975. Each patch takes 16 of
# these points. Mirrored, the ten patches are the whole pot: the rim, two for the body, two for
# the lid, the bottom, two for the handle and two for the spout. The two tables come from GLUT:
#
#   (c) Copyright 1993, Silicon Graphics, Inc. ALL RIGHTS RESERVED
#   Permission to use, copy, modify, and distribute this software for any purpose and without fee
#   is hereby granted, provided that the above copyright notice appear in all copies and that both
#   the copyright notice and this permission notice appear in supporting documentation, and that
#   the name of Silicon Graphics, Inc. not be used in advertising or publicity pertaining to
#   distribution of the software without specific, written prior permission.
POINTS = [
    (0.2, 0, 2.7), (0.2, -0.112, 2.7), (0.112, -0.2, 2.7), (0, -0.2, 2.7),
    (1.3375, 0, 2.53125), (1.3375, -0.749, 2.53125), (0.749, -1.3375, 2.53125), (0, -1.3375, 2.53125),
    (1.4375, 0, 2.53125), (1.4375, -0.805, 2.53125), (0.805, -1.4375, 2.53125), (0, -1.4375, 2.53125),
    (1.5, 0, 2.4), (1.5, -0.84, 2.4), (0.84, -1.5, 2.4), (0, -1.5, 2.4),
    (1.75, 0, 1.875), (1.75, -0.98, 1.875), (0.98, -1.75, 1.875), (0, -1.75, 1.875),
    (2, 0, 1.35), (2, -1.12, 1.35), (1.12, -2, 1.35), (0, -2, 1.35),
    (2, 0, 0.9), (2, -1.12, 0.9), (1.12, -2, 0.9), (0, -2, 0.9),
    (-2, 0, 0.9), (2, 0, 0.45), (2, -1.12, 0.45), (1.12, -2, 0.45),
    (0, -2, 0.45), (1.5, 0, 0.225), (1.5, -0.84, 0.225), (0.84, -1.5, 0.225),
    (0, -1.5, 0.225), (1.5, 0, 0.15), (1.5, -0.84, 0.15), (0.84, -1.5, 0.15),
    (0, -1.5, 0.15), (-1.6, 0, 2.025), (-1.6, -0.3, 2.025), (-1.5, -0.3, 2.25),
    (-1.5, 0, 2.25), (-2.3, 0, 2.025), (-2.3, -0.3, 2.025), (-2.5, -0.3, 2.25),
    (-2.5, 0, 2.25), (-2.7, 0, 2.025), (-2.7, -0.3, 2.025), (-3, -0.3, 2.25),
    (-3, 0, 2.25), (-2.7, 0, 1.8), (-2.7, -0.3, 1.8), (-3, -0.3, 1.8),
    (-3, 0, 1.8), (-2.7, 0, 1.575), (-2.7, -0.3, 1.575), (-3, -0.3, 1.35),
    (-3, 0, 1.35), (-2.5, 0, 1.125), (-2.5, -0.3, 1.125), (-2.65, -0.3, 0.9375),
    (-2.65, 0, 0.9375), (-2, -0.3, 0.9), (-1.9, -0.3, 0.6), (-1.9, 0, 0.6),
    (1.7, 0, 1.425), (1.7, -0.66, 1.425), (1.7, -0.66, 0.6), (1.7, 0, 0.6),
    (2.6, 0, 1.425), (2.6, -0.66, 1.425), (3.1, -0.66, 0.825), (3.1, 0, 0.825),
    (2.3, 0, 2.1), (2.3, -0.25, 2.1), (2.4, -0.25, 2.025), (2.4, 0, 2.025),
    (2.7, 0, 2.4), (2.7, -0.25, 2.4), (3.3, -0.25, 2.4), (3.3, 0, 2.4),
    (2.8, 0, 2.475), (2.8, -0.25, 2.475), (3.525, -0.25, 2.49375), (3.525, 0, 2.49375),
    (2.9, 0, 2.475), (2.9, -0.15, 2.475), (3.45, -0.15, 2.5125), (3.45, 0, 2.5125),
    (2.8, 0, 2.4), (2.8, -0.15, 2.4), (3.2, -0.15, 2.4), (3.2, 0, 2.4),
    (0, 0, 3.15), (0.8, 0, 3.15), (0.8, -0.45, 3.15), (0.45, -0.8, 3.15),
    (0, -0.8, 3.15), (0, 0, 2.85), (1.4, 0, 2.4), (1.4, -0.784, 2.4),
    (0.784, -1.4, 2.4), (0, -1.4, 2.4), (0.4, 0, 2.55), (0.4, -0.224, 2.55),
    (0.224, -0.4, 2.55), (0, -0.4, 2.55), (1.3, 0, 2.55), (1.3, -0.728, 2.55),
    (0.728, -1.3, 2.55), (0, -1.3, 2.55), (1.3, 0, 2.4), (1.3, -0.728, 2.4),
    (0.728, -1.3, 2.4), (0, -1.3, 2.4), (0, 0, 0), (1.425, -0.798, 0),
    (1.5, 0, 0.075), (1.425, 0, 0), (0.798, -1.425, 0), (0, -1.5, 0.075),
    (0, -1.425, 0), (1.5, -0.84, 0.075), (0.84, -1.5, 0.075),
]
PATCHES = [
    [102, 103, 104, 105, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15],
    [12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27],
    [24, 25, 26, 27, 29, 30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40],
    [96, 96, 96, 96, 97, 98, 99, 100, 101, 101, 101, 101, 0, 1, 2, 3],
    [0, 1, 2, 3, 106, 107, 108, 109, 110, 111, 112, 113, 114, 115, 116, 117],
    [118, 118, 118, 118, 124, 122, 119, 121, 123, 126, 125, 120, 40, 39, 38, 37],
    [41, 42, 43, 44, 45, 46, 47, 48, 49, 50, 51, 52, 53, 54, 55, 56],
    [53, 54, 55, 56, 57, 58, 59, 60, 61, 62, 63, 64, 28, 65, 66, 67],
    [68, 69, 70, 71, 72, 73, 74, 75, 76, 77, 78, 79, 80, 81, 82, 83],
    [80, 81, 82, 83, 84, 85, 86, 87, 88, 89, 90, 91, 92, 93, 94, 95],
]


def options():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    p = argparse.ArgumentParser(prog="teapot.py")
    p.add_argument("out")
    p.add_argument("--frames", type=int, default=24)
    p.add_argument("--samples", type=int, default=32)
    p.add_argument("--resolution", default="640x360")
    p.add_argument("--engine", default="CYCLES")
    p.add_argument("--missing", action="store_true")
    return p.parse_args(argv)


def teapot(steps=24):
    """The teapot as a mesh, with every patch cut into steps by steps faces."""
    t = np.linspace(0, 1, steps + 1)
    weights = np.stack([(1 - t) ** 3, 3 * t * (1 - t) ** 2, 3 * t ** 2 * (1 - t), t ** 3], 1)
    vertices, faces = [], []
    for number, patch in enumerate(PATCHES):
        points = np.array(POINTS)[patch].reshape(4, 4, 3)
        copies = [points, points[:, ::-1] * (1, -1, 1)]
        if number < 6:  # everything but the handle and the spout is round
            copies += [points[:, ::-1] * (-1, 1, 1), points * (-1, -1, 1)]
        for copy in copies:
            first = len(vertices) * (steps + 1) ** 2
            vertices.append(np.einsum("ui,vj,ijk->uvk", weights, weights, copy).reshape(-1, 3))
            for u in range(steps):
                for v in range(steps):
                    corner = first + u * (steps + 1) + v
                    faces.append((corner, corner + 1, corner + steps + 2, corner + steps + 1))
    mesh = bpy.data.meshes.new("Teapot")
    mesh.from_pydata(np.concatenate(vertices).tolist(), [], faces)
    pot = bpy.data.objects.new("Teapot", mesh)
    bpy.context.scene.collection.objects.link(pot)
    bpy.context.view_layer.objects.active = pot
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.remove_doubles(threshold=0.0001)
    bpy.ops.mesh.normals_make_consistent()
    bpy.ops.object.mode_set(mode="OBJECT")
    mesh.shade_smooth()
    return pot


def floor_picture(path, size=2048, across=120):
    """Save the picture on the floor, a wave of small dots."""
    y, x = np.mgrid[0:size, 0:size] / size
    wave = np.exp(-((y - 0.62 - 0.06 * np.sin(2 * math.pi * x)) / 0.09) ** 2)
    away = np.hypot(x * across % 1 - 0.5, y * across % 1 - 0.5)
    dot = np.clip((0.22 * wave - away) * size / across / 2 + 0.5, 0, 1)[..., None]
    pixels = np.ones((size, size, 4), np.float32)
    pixels[..., :3] = (1 - dot) * GROUND + dot * DOTS
    image = bpy.data.images.new("dots", size, size)
    image.pixels.foreach_set(pixels.ravel())
    image.filepath_raw = path + ".part"
    image.file_format = "PNG"
    image.save()
    bpy.data.images.remove(image)
    os.replace(path + ".part", path)


def floor_image(out):
    """The picture on the floor: next to a .blend, and inside every other kind of file."""
    inside = not out.lower().endswith(".blend")
    with tempfile.TemporaryDirectory(prefix="qubera-render-") as tmp:
        path = os.path.join(tmp if inside else os.path.dirname(out),
                            "textures", "teapot-floor.png")
        if not os.path.exists(path):  # another teapot can be here already
            os.makedirs(os.path.dirname(path), exist_ok=True)
            floor_picture(path)
        image = bpy.data.images.load(path)
        if inside:
            image.pack()
        else:
            image.filepath = "//textures/teapot-floor.png"
    return image


def material(name, color=(1, 1, 1), image=None, **settings):
    result = bpy.data.materials.new(name)
    nodes = result.node_tree.nodes
    surface = next(node for node in nodes if node.type == "BSDF_PRINCIPLED")
    surface.inputs["Base Color"].default_value = (*color, 1)
    for setting, value in settings.items():
        surface.inputs[setting].default_value = value
    if image:
        texture = nodes.new("ShaderNodeTexImage")
        texture.image = image
        result.node_tree.links.new(texture.outputs["Color"], surface.inputs["Base Color"])
    return result


def look_at(thing, target):
    thing.rotation_euler = (Vector(target) - thing.location).to_track_quat("-Z", "Y").to_euler()


def softbox(place, power, width, height):
    """A large lamp. It lights the scene, and the gold shows it as a bright stripe."""
    lamp = bpy.data.lights.new("Softbox", "AREA")
    lamp.shape, lamp.size, lamp.size_y = "RECTANGLE", width, height
    lamp.energy, lamp.color = power, (1, 0.95, 0.86)
    box = bpy.data.objects.new("Softbox", lamp)
    box.location = place
    look_at(box, (0, 0, 1.4))
    bpy.context.scene.collection.objects.link(box)


def set_engine(scene, engine):
    names = {"eevee": ("BLENDER_EEVEE_NEXT", "BLENDER_EEVEE")}
    for name in names.get(engine, (engine,)):
        try:
            scene.render.engine = name
            return
        except TypeError:
            continue
    # This Blender does not have the engine: register an empty one with the same id.
    bpy.utils.register_class(type("SavedEngine", (bpy.types.RenderEngine,),
                                  {"bl_idname": engine, "bl_label": engine}))
    scene.render.engine = engine


def save(out):
    """Save the scene as the kind of file that the name asks for."""
    kind = os.path.splitext(out)[1].lower()
    if kind == ".usdz":
        bpy.ops.wm.usd_export(filepath=out, export_animation=True)
    elif kind == ".fbx":
        bpy.ops.export_scene.fbx(filepath=out, path_mode="COPY", embed_textures=True)
    elif kind == ".glb":
        bpy.ops.export_scene.gltf(filepath=out, export_cameras=True, export_lights=True)
    elif kind == ".abc":
        bpy.ops.wm.alembic_export(filepath=out)
    else:
        bpy.ops.wm.save_as_mainfile(filepath=out, compress=False)


def main():
    o = options()
    out = os.path.abspath(o.out)
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.context.preferences.edit.keyframe_new_interpolation_type = "LINEAR"
    scene = bpy.context.scene
    scene.name = "Teapot"

    pot = teapot()
    pot.data.materials.append(material("Gold", GOLD, Metallic=1, Roughness=0.17))
    # The last frame is one step before the first, so that the film starts again without a jump.
    for frame in {1, o.frames}:
        pot.rotation_euler.z = math.radians(-32) + 2 * math.pi * (frame - 1) / o.frames
        pot.keyframe_insert("rotation_euler", frame=frame)

    bpy.ops.mesh.primitive_plane_add(size=40)
    picture = floor_image(out)
    bpy.context.object.data.materials.append(material("Floor", image=picture, Roughness=0.8))
    if o.missing:
        lost = bpy.data.images.new("lost", 4, 4)
        lost.source = "FILE"
        lost.filepath = "//textures/missing.png"
        pot.data.materials.append(material("Lost", image=lost))

    softbox((-3, 12, 24), 6600, 26, 18)
    softbox((-9, -6, 4), 150, 1.4, 9)
    softbox((-10, -3, 4), 70, 3, 9)
    softbox((9, 0, 4), 200, 2, 8)
    scene.world = bpy.data.worlds.new("World")
    room = next(node for node in scene.world.node_tree.nodes if node.type == "BACKGROUND")
    room.inputs["Color"].default_value = (1, 0.66, 0.34, 1)
    room.inputs["Strength"].default_value = 0.26

    camera = bpy.data.objects.new("Camera", bpy.data.cameras.new("Camera"))
    camera.data.lens = 85
    camera.location = (0, -19, 8)
    look_at(camera, (0.1, 0, 1.35))
    scene.collection.objects.link(camera)
    scene.camera = camera

    width, height = (int(v) for v in o.resolution.lower().split("x"))
    scene.render.resolution_x, scene.render.resolution_y = width, height
    scene.frame_start, scene.frame_end = 1, o.frames
    scene.view_settings.view_transform = "Standard"
    scene.render.engine = "CYCLES"
    scene.cycles.samples = o.samples
    set_engine(scene, o.engine)
    save(out)
    print("Saved", out)


main()
