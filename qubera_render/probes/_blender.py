"""Shared helpers for the scripts that run inside Blender."""

import glob
import json
import os
import sys

import bpy

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from qubera_render import blendfile  # noqa: E402


def args():
    """Return (result path, options) from the arguments after `--`."""
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    if not argv:
        raise SystemExit("usage: blender -b FILE --python PROBE -- RESULT.json [OPTIONS-JSON]")
    options = json.loads(argv[1]) if len(argv) > 1 else {}
    return argv[0], options


def write(path, data):
    tmp = path + ".part"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, path)


def opened_file(expected):
    """Blender falls back to its startup scene when it cannot open a file. Catch that."""
    loaded = bpy.data.filepath
    if not loaded or os.path.realpath(loaded) != os.path.realpath(expected):
        return False
    return True


def too_new():
    """Why this Blender is too old for the open file, or None. It opens a newer file, but drops
    what it does not know."""
    saved, here = tuple(bpy.data.version)[:2], bpy.app.version[:2]
    if saved <= here:
        return None
    return "the scene was saved with Blender %d.%d and may lose data in this Blender %d.%d" % (
        saved + here)


def raw_engines():
    """Engine ids as saved in the file, by scene name; None when the file cannot be read."""
    try:
        info = blendfile.read_scenes(bpy.data.filepath)
    except Exception:
        return None
    return {s["name"]: s["engine"] for s in info["scenes"]}


def scene_engine(scene, raw):
    if raw and scene.name in raw:
        return raw[scene.name], "file"
    return scene.render.engine, "blender"


def _exists(path, kind, source=None):
    if "<UDIM>" in path or "<UVTILE>" in path:
        pattern = path.replace("<UDIM>", "[0-9][0-9][0-9][0-9]").replace("<UVTILE>", "u*_v*")
        return bool(glob.glob(pattern))
    if kind == "cache" or os.path.isdir(path):
        return os.path.exists(path)
    if source == "SEQUENCE" and not os.path.exists(path):
        folder = os.path.dirname(path)
        return os.path.isdir(folder) and bool(os.listdir(folder))
    return os.path.isfile(path)


def external_files():
    """Every file the scene reads from disk, with its kind, whether it exists, and packed items."""
    found = []
    packed = 0

    def add(kind, owner, path, is_packed, source=None):
        nonlocal packed
        if not path:
            return
        if is_packed:
            packed += 1
            return
        absolute = os.path.normpath(bpy.path.abspath(path, library=owner.library))
        found.append(
            {
                "kind": kind,
                "owner": owner.name,
                "path": absolute,
                "exists": _exists(absolute, kind, source),
            }
        )

    for image in bpy.data.images:
        if image.source in {"FILE", "SEQUENCE", "MOVIE", "TILED"}:
            is_packed = image.packed_file is not None or len(getattr(image, "packed_files", ())) > 0
            add("image", image, image.filepath, is_packed, image.source)
    for library in bpy.data.libraries:
        add("library", library, library.filepath, library.packed_file is not None)
    for font in bpy.data.fonts:
        if font.filepath != "<builtin>":
            add("font", font, font.filepath, font.packed_file is not None)
    for sound in bpy.data.sounds:
        add("sound", sound, sound.filepath, sound.packed_file is not None)
    for clip in bpy.data.movieclips:
        add("movie clip", clip, clip.filepath, False)
    for volume in getattr(bpy.data, "volumes", []):
        add("volume", volume, volume.filepath, volume.packed_file is not None)
    for cache in bpy.data.cache_files:
        add("cache", cache, cache.filepath, False)
    return found, packed


def scripted_drivers():
    """Drivers with Python expressions. They do not run when scripts are off."""
    count, seen = 0, set()
    for name in dir(bpy.data):
        collection = getattr(bpy.data, name, None)
        if not isinstance(collection, bpy.types.bpy_prop_collection):
            continue
        for block in collection:
            animation = getattr(block, "animation_data", None)
            if not animation or block.as_pointer() in seen:
                continue  # Blender 5.3 also has one list with every block in it
            seen.add(block.as_pointer())
            for curve in animation.drivers:
                driver = curve.driver
                if driver.type == "SCRIPTED" and not getattr(driver, "is_simple_expression", False):
                    count += 1
    return count
