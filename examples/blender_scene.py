"""Build a small Cycles scene and save it: a gold ring turning over a checker floor.

blender -b --factory-startup --python examples/blender_scene.py -- OUT.blend [options]

Options:
  --engine ID       save the scene with this engine id; an id that Blender does not know
                    (such as octane) is registered as an empty engine just to save the file
  --missing         also use a texture file that does not exist
  --frames N        length of the animation (default 24)
  --samples N       Cycles samples (default 32)
  --resolution WxH  render size (default 640x360)
"""

import argparse
import math
import os
import sys

import bpy


def options():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    p = argparse.ArgumentParser(prog="blender_scene.py")
    p.add_argument("out")
    p.add_argument("--engine", default="CYCLES")
    p.add_argument("--missing", action="store_true")
    p.add_argument("--frames", type=int, default=24)
    p.add_argument("--samples", type=int, default=32)
    p.add_argument("--resolution", default="640x360")
    return p.parse_args(argv)


def checker_texture(folder):
    os.makedirs(folder, exist_ok=True)
    size = 64
    image = bpy.data.images.new("checker", size, size)
    dark, light = (0.10, 0.08, 0.06, 1.0), (0.32, 0.27, 0.20, 1.0)
    pixels = []
    for y in range(size):
        for x in range(size):
            pixels.extend(light if (x // 8 + y // 8) % 2 else dark)
    image.pixels = pixels
    image.filepath_raw = os.path.join(folder, "checker.png")
    image.file_format = "PNG"
    image.save()
    image.filepath = "//textures/checker.png"
    return image


def material(name, color, metallic, roughness, image=None):
    mat = bpy.data.materials.new(name)
    if hasattr(mat, "use_nodes"):
        mat.use_nodes = True
    nodes = mat.node_tree.nodes
    bsdf = next(n for n in nodes if n.type == "BSDF_PRINCIPLED")
    bsdf.inputs["Base Color"].default_value = color
    bsdf.inputs["Metallic"].default_value = metallic
    bsdf.inputs["Roughness"].default_value = roughness
    if image is not None:
        tex = nodes.new("ShaderNodeTexImage")
        tex.image = image
        mat.node_tree.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
    return mat


def set_engine(scene, engine):
    aliases = {"eevee": ("BLENDER_EEVEE_NEXT", "BLENDER_EEVEE")}
    for candidate in aliases.get(engine, (engine,)):
        try:
            scene.render.engine = candidate
            return candidate
        except TypeError:
            continue
    # Not an engine of this Blender: register an empty one with the same id, then save.
    engine_class = type("SavedEngine", (bpy.types.RenderEngine,),
                        {"bl_idname": engine, "bl_label": engine})
    bpy.utils.register_class(engine_class)
    scene.render.engine = engine
    return engine


def main():
    o = options()
    out = os.path.abspath(o.out)
    folder = os.path.dirname(out)
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.name = "Ring"

    bpy.ops.mesh.primitive_plane_add(size=12)
    floor = bpy.context.object
    floor.name = "Floor"
    checker = checker_texture(os.path.join(folder, "textures"))
    floor.data.materials.append(material("Floor", (1, 1, 1, 1), 0.0, 0.6, checker))

    bpy.ops.mesh.primitive_torus_add(major_radius=1.2, minor_radius=0.28, location=(0, 0, 1.4))
    ring = bpy.context.object
    ring.name = "Ring"
    bpy.ops.object.shade_smooth()
    ring.data.materials.append(material("Gold", (0.88, 0.75, 0.50, 1), 1.0, 0.22))
    ring.rotation_euler = (math.radians(70), 0, 0)
    ring.keyframe_insert("rotation_euler", frame=1)
    ring.rotation_euler = (math.radians(70), 0, math.radians(180))
    ring.keyframe_insert("rotation_euler", frame=max(2, o.frames))

    if o.missing:
        lost = bpy.data.images.new("lost", 4, 4)
        lost.source = "FILE"
        lost.filepath = "//textures/missing.png"
        ring.data.materials.append(material("Lost", (1, 1, 1, 1), 0.0, 0.5, lost))

    bpy.ops.object.light_add(type="AREA", location=(-3, -3, 5))
    light = bpy.context.object
    light.data.energy = 900
    light.data.size = 3
    light.rotation_euler = (math.radians(35), 0, math.radians(-45))

    bpy.ops.object.camera_add(location=(0, -8.2, 2.4), rotation=(math.radians(81), 0, 0))
    scene.camera = bpy.context.object

    world = bpy.data.worlds.new("World")
    if hasattr(world, "use_nodes"):
        world.use_nodes = True
    background = next(n for n in world.node_tree.nodes if n.type == "BACKGROUND")
    background.inputs["Color"].default_value = (0.13, 0.10, 0.07, 1)
    scene.world = world

    width, height = (int(v) for v in o.resolution.lower().split("x"))
    scene.render.resolution_x, scene.render.resolution_y = width, height
    scene.render.resolution_percentage = 100
    scene.frame_start, scene.frame_end = 1, o.frames
    scene.render.engine = "CYCLES"
    scene.cycles.samples = o.samples
    scene.cycles.use_denoising = False
    saved = set_engine(scene, o.engine)

    bpy.ops.wm.save_as_mainfile(filepath=out, compress=False)
    print("SAVED %s engine=%s" % (out, saved))


main()
