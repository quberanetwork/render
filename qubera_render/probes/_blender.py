# SPDX-FileCopyrightText: 2026 Qubera
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Shared helpers for the scripts that run inside Blender."""

import json
import os
import re
import sys

import bpy

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from qubera_render import blendfile  # noqa: E402

IMAGES = {"FILE": "image", "TILED": "image", "SEQUENCE": "image sequence", "MOVIE": "movie"}


def args():
    """Return (result path, options) from the arguments after `--`."""
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    if not argv:
        raise SystemExit("usage: blender -b FILE --python PROBE -- RESULT.json [OPTIONS.json]")
    if len(argv) == 1:
        return argv[0], {}
    with open(argv[1], encoding="utf-8") as f:
        return argv[0], json.load(f)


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


def use_camera(scene, name):
    """Look through the camera with this name. Returns what is wrong, or None."""
    cameras = [thing for thing in scene.objects if thing.type == "CAMERA"]
    for camera in cameras:
        if camera.name.lower() == name.lower():
            scene.camera = camera
            return None
    return "there is no camera called %s; the scene has %s" % (
        name, ", ".join(camera.name for camera in cameras) or "no camera")


def too_new():
    """Why this Blender is too old for the open file, or None. It opens a newer file, but drops
    what it does not know."""
    saved, here = tuple(bpy.data.version)[:2], bpy.app.version[:2]
    if saved <= here:
        return None
    return ("the scene was saved with Blender %d.%d and may lose data in this Blender %d.%d, so "
            "install %d.%d or newer, or add --blender and its path" % (saved + here + saved))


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


def image_users():
    """Everything that shows an image, with the settings that choose a picture of a sequence."""
    holders = list(bpy.data.textures)
    for block in (*bpy.data.node_groups, *bpy.data.materials, *bpy.data.worlds, *bpy.data.lights):
        tree = getattr(block, "node_tree", block)
        holders += tree.nodes if tree else ()
    for holder in holders:
        user = getattr(holder, "image_user", holder)
        if getattr(holder, "image", None) and hasattr(user, "frame_start"):
            yield holder.image, user


def _picture_number(user, frame):
    """The picture of a sequence that belongs to a frame, or None before the sequence starts."""
    place, length = frame - user.frame_start + 1, user.frame_duration
    if getattr(user, "use_cyclic", False) and length:
        place = (place - 1) % length + 1
    return max(0, min(place, length) + user.frame_offset) if place > 0 else None


def _picture_numbers(frames):
    """For each sequence, the numbers of the pictures that these frames need."""
    users = [(image, user) for image, user in image_users() if image.source == "SEQUENCE"]
    users += [(volume, volume) for volume in bpy.data.volumes if volume.is_sequence]
    animated = any(user.id_data.animation_data for _, user in users)
    scene, numbers = bpy.context.scene, {}
    now = scene.frame_current
    for frame in frames:
        if animated:  # keyframes or a driver can choose the picture
            scene.frame_set(frame)
        for owner, user in users:
            numbers.setdefault(owner, set()).add(_picture_number(user, frame))
    if animated:
        scene.frame_set(now)
    return {owner: sorted(found - {None}) for owner, found in numbers.items()}


def _files(owner, path, numbers):
    """The files behind a path: one for each tile, or for each picture of a sequence."""
    if getattr(owner, "source", None) == "TILED":
        tiles = [tile.number - 1001 for tile in owner.tiles]
        names = [path.replace("<UDIM>", str(tile + 1001)).replace(
            "<UVTILE>", "u%d_v%d" % (tile % 10 + 1, tile // 10 + 1)) for tile in tiles]
        return list(dict.fromkeys(names))
    folder, name = os.path.split(path)
    stem, end = os.path.splitext(name)
    # Blender counts in the last digits of the name, or behind it when it has none.
    names = [re.sub(r"\d+(?=\D*$)|$", lambda old: str(number).zfill(len(old[0])), stem, count=1)
             for number in numbers]
    return [os.path.join(folder, name + end) for name in names] or [path]


def external_files(frames=()):
    """Every file the scene reads from disk, and the number of packed items. A sequence has a file
    for each picture that these frames need, or else only the one it is named after."""
    found, packed, known = [], 0, set()
    numbers = _picture_numbers(frames)

    def full(owner, path):
        path = os.path.normpath(bpy.path.abspath(path, library=owner.library))
        known.add(path)
        return path

    def add(kind, owner, path, is_packed=False):
        nonlocal packed
        if is_packed and path:
            packed += 1
        elif path:
            for file in _files(owner, full(owner, path), numbers.get(owner, ())):
                found.append({"kind": kind, "owner": owner.name, "path": file,
                              "exists": os.path.exists(file), "linked": bool(owner.library)})

    for image in bpy.data.images:
        if image.source in IMAGES:
            is_packed = image.packed_file is not None or len(getattr(image, "packed_files", ())) > 0
            add(IMAGES[image.source], image, image.filepath, is_packed)
    for library in bpy.data.libraries:
        # Blender 5 can keep linked data in the .blend itself, and then leaves its library alone.
        if library.users_id and not getattr(library, "is_archive", False):
            add("library", library, library.filepath, library.packed_file is not None)
        full(library, library.filepath)
    for font in bpy.data.fonts:
        if font.filepath != "<builtin>":
            add("font", font, font.filepath, font.packed_file is not None)
    for sound in bpy.data.sounds:
        add("sound", sound, sound.filepath, sound.packed_file is not None)
    for clip in bpy.data.movieclips:
        add("movie clip", clip, clip.filepath)
    for volume in bpy.data.volumes:
        add("volume", volume, volume.filepath)  # Blender packs it, but never reads it back
    for cache in bpy.data.cache_files:
        add("cache", cache, cache.filepath)
    for text in bpy.data.texts:
        full(text, text.filepath)  # no part of the picture
    # Blender lists more, like lamp profiles, simulations on disk and strips in the video editor.
    # A .blend that it adds here is not a library, but the place of its own brushes.
    others = {os.path.normpath(path) for path in bpy.utils.blend_paths(absolute=True)} - known
    for path in sorted(others):
        if os.path.exists(path) and not path.endswith(".blend"):
            found.append({"kind": "other file", "owner": os.path.basename(path), "path": path,
                          "exists": True, "linked": False})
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
