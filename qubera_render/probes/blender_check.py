"""Inside Blender: describe the scenes of the open .blend file as JSON.

blender -b --factory-startup --disable-autoexec FILE.blend --python blender_check.py -- OUT.json '{"file": "FILE.blend"}'
"""

import os
import sys

import bpy

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _blender  # noqa: E402


def output_of(scene):
    image = scene.render.image_settings
    media = getattr(image, "media_type", None)
    video = media == "VIDEO" or image.file_format in {"FFMPEG", "AVI_JPEG", "AVI_RAW"}
    return {
        "format": image.file_format,
        "color_mode": image.color_mode,
        "color_depth": image.color_depth,
        "path": scene.render.filepath,
        "video": video,
    }


def cycles_of(scene):
    c = scene.cycles
    return {
        "samples": c.samples,
        "adaptive": c.use_adaptive_sampling,
        "noise_threshold": round(c.adaptive_threshold, 6),
        "denoise": c.use_denoising,
        "denoiser": c.denoiser if c.use_denoising else None,
        "device": c.device,
        "time_limit": c.time_limit,
    }


def describe(scene, raw):
    engine, source = _blender.scene_engine(scene, raw)
    render = scene.render
    frames = list(range(scene.frame_start, scene.frame_end + 1, max(1, scene.frame_step)))
    data = {
        "name": scene.name,
        "engine_id": engine,
        "engine_source": source,
        "frame_start": scene.frame_start,
        "frame_end": scene.frame_end,
        "frame_step": scene.frame_step,
        "frames": len(frames),
        "fps": round(render.fps / render.fps_base, 3),
        "resolution": [render.resolution_x, render.resolution_y],
        "percentage": render.resolution_percentage,
        "camera": scene.camera.name if scene.camera else None,
        "output": output_of(scene),
        "view_layers": sum(1 for layer in scene.view_layers if layer.use),
    }
    if engine == "CYCLES":
        data["cycles"] = cycles_of(scene)
    elif engine in {"BLENDER_EEVEE", "BLENDER_EEVEE_NEXT"}:
        data["eevee"] = {"samples": scene.eevee.taa_render_samples}
    return data


def main():
    out, options = _blender.args()
    expected = options.get("file")
    if expected and not _blender.opened_file(expected):
        _blender.write(out, {"error": "Blender could not open the file"})
        return
    raw = _blender.raw_engines()
    files, packed = _blender.external_files()
    scenes = [describe(scene, raw) for scene in bpy.data.scenes]
    result = {
        "app": "blender",
        "app_version": bpy.app.version_string,
        "file": bpy.data.filepath,
        "file_size": os.path.getsize(bpy.data.filepath),
        "saved_with": "%d.%d" % tuple(bpy.data.version)[:2],
        "too_new": _blender.too_new(),
        "active_scene": bpy.context.scene.name,
        "scenes": scenes,
        "files": files,
        "packed_files": packed,
        "scripted_drivers": _blender.scripted_drivers(),
        "scripts": [text.name for text in bpy.data.texts if text.use_module],
    }
    _blender.write(out, result)


main()
