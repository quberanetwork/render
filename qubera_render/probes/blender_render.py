# SPDX-FileCopyrightText: 2026 Qubera
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Inside Blender: render frames of a Cycles scene and write a manifest after every frame.

Options (JSON): file, scene, camera (its name), frames (list), resolution ([w, h] or null),
percentage, samples, denoise (also when the scene does not), device ("cpu", "gpu" or "auto"),
threads (0 = all), format ("PNG" or "OPEN_EXR"), out_dir, picture (a PNG to make of the frames, side
by side), finished (frames of an earlier run, as in its manifest), and for the manifest:
fingerprint, tool, scene_file, other_frames (from the same render, that this film leaves out) and
source (what is known about a scene from another program).
"""

import hashlib
import json
import os
import sys
import time

import bpy

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _blender  # noqa: E402

GPU_TYPES = ("OPTIX", "CUDA", "HIP", "ONEAPI", "METAL")


def usable(device, kind):
    # The graphics card of a virtual Mac has the name "Apple Paravirtual device". Cycles never
    # finishes a frame on it.
    return device.type == kind and "Paravirtual" not in device.name


def use_cpu(scene, prefs):
    scene.cycles.device = "CPU"
    prefs.refresh_devices()
    return {"type": "CPU", "names": [d.name for d in prefs.devices if d.type == "CPU"][:1]}


def pick_device(scene, wanted):
    prefs = bpy.context.preferences.addons["cycles"].preferences
    if wanted == "cpu":
        return use_cpu(scene, prefs)
    for kind in GPU_TYPES:
        try:
            prefs.compute_device_type = kind
        except TypeError:
            continue
        prefs.refresh_devices()
        devices = [d for d in prefs.devices if usable(d, kind)]
        if devices:
            for d in prefs.devices:
                d.use = usable(d, kind)
            scene.cycles.device = "GPU"
            return {"type": kind, "names": [d.name for d in devices]}
    if wanted == "gpu":
        raise RuntimeError("no GPU that Cycles can use was found")
    return use_cpu(scene, prefs)


def set_format(scene, fmt):
    image = scene.render.image_settings
    if hasattr(image, "media_type"):
        image.media_type = "IMAGE"
    image.file_format = fmt
    if fmt == "PNG":
        image.color_mode = "RGBA"
        image.color_depth = "8"
    else:
        image.color_mode = "RGBA"
        image.color_depth = "16"
        image.exr_codec = "ZIP"
    scene.render.use_file_extension = True
    return "png" if fmt == "PNG" else "exr"


def leave_out_metadata(render):
    """Blender writes the date, the render time and the path of the scene into every picture.
    Without them a PNG shows nothing about the computer, and the same scene gives the same file
    again. A scene that burns them into the picture keeps them."""
    if not render.use_stamp:
        for name in dir(render):
            if name.startswith("use_stamp_") and name != "use_stamp_labels":
                setattr(render, name, False)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def side_by_side(paths, target, gap=8):
    """Save the frames in one PNG, from left to right with a white line between them."""
    import numpy as np  # here, because a film does not need it

    row = []
    for path in paths:
        image = bpy.data.images.load(path)
        wide, high = image.size
        pixels = np.empty(wide * high * 4, np.float32)
        image.pixels.foreach_get(pixels)
        row += [pixels.reshape(high, wide, 4), np.ones((high, gap, 4), np.float32)]
    pixels = np.concatenate(row[:-1], axis=1)
    picture = bpy.data.images.new("picture", pixels.shape[1], pixels.shape[0], alpha=True)
    picture.pixels.foreach_set(pixels.ravel())
    picture.filepath_raw, picture.file_format = target, "PNG"
    picture.save()


def main():
    out, o = _blender.args()

    def refuse(error):
        """The frames of an earlier run still count when this one does not start."""
        _blender.write(out, {"error": error, "fingerprint": o.get("fingerprint"),
                             "scene_file": o.get("scene_file"), "frames": o.get("finished", []),
                             "other_frames": o.get("other_frames", [])})

    if o.get("file") and not _blender.opened_file(o["file"]):
        refuse("Blender could not open the file")
        return
    scene = bpy.data.scenes[o["scene"]] if o.get("scene") else bpy.context.scene
    raw = _blender.raw_engines()
    engine, _ = _blender.scene_engine(scene, raw)
    if engine != "CYCLES":
        refuse("the scene uses %s, and not Cycles" % engine)
        return
    wrong = o.get("camera") and _blender.use_camera(scene, o["camera"])
    if wrong or scene.camera is None:
        refuse(wrong or "the scene needs an active camera")
        return

    render = scene.render
    if o.get("resolution"):
        render.resolution_x, render.resolution_y = o["resolution"]
        render.resolution_percentage = 100
    if o.get("percentage"):
        render.resolution_percentage = int(o["percentage"])
    if o.get("samples"):
        scene.cycles.samples = int(o["samples"])
    if o.get("denoise"):
        scene.cycles.use_denoising = True
    threads = int(o.get("threads") or 0)
    render.threads_mode = "FIXED" if threads else "AUTO"
    if threads:
        render.threads = threads
    render.use_persistent_data = True
    for _, user in _blender.image_users():
        user.use_auto_refresh = True  # persistent data stays at the first picture without it
    ext = set_format(scene, o.get("format", "PNG"))
    leave_out_metadata(render)
    try:
        device = pick_device(scene, o.get("device", "auto"))
    except RuntimeError as error:
        refuse(str(error))
        return

    out_dir = os.path.abspath(o["out_dir"])
    os.makedirs(out_dir, exist_ok=True)
    finished = {frame["frame"]: frame for frame in o.get("finished", ())}
    manifest = {
        "tool": o.get("tool"),
        "fingerprint": o.get("fingerprint"),
        "blender": bpy.app.version_string,
        "scene_file": o.get("scene_file"),
        "scene": scene.name,
        "camera": scene.camera.name,
        "engine": engine,
        "device": device,
        "resolution": [
            render.resolution_x * render.resolution_percentage // 100,
            render.resolution_y * render.resolution_percentage // 100,
        ],
        "fps": render.fps,
        "fps_base": render.fps_base,
        "samples": scene.cycles.samples,
        "threads": threads or None,
        "total_seconds": round(sum(frame["seconds"] for frame in finished.values()), 3),
        "frames_requested": len(o["frames"]),
        "frames": sorted(finished.values(), key=lambda frame: frame["frame"]),
    }
    if o.get("other_frames"):
        manifest["other_frames"] = o["other_frames"]
    if o.get("source"):
        manifest["source"] = o["source"]
    _blender.write(out, manifest)
    print("QR-DEVICE " + json.dumps(dict(device, blender=bpy.app.version_string.split()[0])),
          flush=True)
    for frame in o["frames"]:
        if frame in finished:
            continue
        scene.frame_set(frame)
        stem = "frame_%04d" % frame
        render.filepath = os.path.join(out_dir, stem)
        t0 = time.perf_counter()
        done = bpy.ops.render.render(write_still=True, scene=scene.name)
        seconds = time.perf_counter() - t0
        name = "%s.%s" % (stem, ext)
        path = os.path.join(out_dir, name)
        if "FINISHED" not in done or not os.path.isfile(path):
            manifest["error"] = "frame %d was not rendered" % frame
            _blender.write(out, manifest)
            return
        manifest["frames"].append(
            {
                "frame": frame,
                "file": name,
                "bytes": os.path.getsize(path),
                "sha256": sha256(path),
                "seconds": round(seconds, 3),
            }
        )
        manifest["frames"].sort(key=lambda frame: frame["frame"])
        manifest["total_seconds"] = round(sum(f["seconds"] for f in manifest["frames"]), 3)
        _blender.write(out, manifest)
        print("QR-FRAME %d %.3f" % (frame, seconds), flush=True)
    if o.get("picture"):
        side_by_side([os.path.join(out_dir, frame["file"]) for frame in manifest["frames"]],
                     o["picture"])


main()
