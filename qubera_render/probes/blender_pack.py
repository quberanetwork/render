# SPDX-FileCopyrightText: 2026 Qubera
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Inside Blender: pack the files a scene uses into a copy of the .blend file.

Options (JSON): file, out_dir, camera (the name of the one to look through). The original file is
never changed: the copy goes to out_dir. What stays outside, like image sequences, movies and
volumes, is listed.
"""

import hashlib
import os
import sys

import bpy

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _blender  # noqa: E402


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main():
    out, o = _blender.args()
    if o.get("file") and not _blender.opened_file(o["file"]):
        _blender.write(out, {"error": "Blender could not open the file"})
        return
    if _blender.too_new():  # the copy would be saved without the lost data
        _blender.write(out, {"error": _blender.too_new()})
        return
    wrong = o.get("camera") and _blender.use_camera(bpy.context.scene, o["camera"])
    if wrong:
        _blender.write(out, {"error": wrong})
        return
    before, packed_before = _blender.external_files()
    steps = [bpy.ops.file.pack_all]
    if any(f["kind"] == "library" for f in before):
        # Blender packs no library at all when one of them has an absolute path.
        steps += [bpy.ops.file.make_paths_relative, bpy.ops.file.pack_libraries]
    for pack in steps:
        try:
            pack()
        except RuntimeError as error:
            # Blender raises when a file is missing; it still packs every file it can read.
            print("pack:", error)
    after, packed_after = _blender.external_files()

    still_outside = {(f["kind"], f["path"]) for f in after}
    newly_packed = [f for f in before if (f["kind"], f["path"]) not in still_outside]

    out_dir = os.path.abspath(o["out_dir"])
    os.makedirs(out_dir, exist_ok=True)
    target = os.path.join(out_dir, os.path.basename(bpy.data.filepath))
    bpy.ops.wm.save_as_mainfile(filepath=target, copy=True, compress=True)

    _blender.write(
        out,
        {
            "app": "blender",
            "scene_file": target,
            "bytes": os.path.getsize(target),
            "sha256": sha256(target),
            "packed_now": newly_packed,
            "packed_already": packed_before,
            "not_packed": after,
        },
    )


main()
