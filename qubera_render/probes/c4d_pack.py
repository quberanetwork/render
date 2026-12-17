"""Inside Cinema 4D: save a .c4d scene with every file it uses into one folder.

c4dpy c4d_pack.py OUT.json '{"file": "/abs/scene.c4d", "out_dir": "/abs/folder"}'
This is Cinema 4D's own "Save Project with Assets". The original file is never changed.
"""

import os
import sys

import c4d

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _c4d  # noqa: E402


def main():
    out, o = _c4d.args()
    doc = _c4d.load(o["file"])
    if doc is None:
        _c4d.write(out, {"error": "Cinema 4D could not open the file"})
        return
    out_dir = os.path.abspath(o["out_dir"])
    os.makedirs(out_dir, exist_ok=True)
    assets, missing = [], []
    flags = (
        c4d.SAVEPROJECT_ASSETS
        | c4d.SAVEPROJECT_SCENEFILE
        | c4d.SAVEPROJECT_DONTTOUCHDOCUMENT
        | c4d.SAVEPROJECT_DONTFAILONMISSINGASSETS
        | c4d.SAVEPROJECT_USEDOCUMENTNAMEASFILENAME
    )
    target = os.path.join(out_dir, os.path.basename(o["file"]))
    if os.path.isfile(target):
        os.remove(target)  # a copy of an earlier run must not pass for this one
    ok = c4d.documents.SaveProject(doc, flags, out_dir, assets, missing)
    # The asset list also names the scene itself, in its old and in its new place.
    scene_itself = {os.path.realpath(o["file"]), os.path.realpath(target)}
    missing_names = sorted({a.get("filename") for a in missing if a.get("filename")})
    copied = sorted(
        p
        for p in {a.get("filename") for a in assets if a.get("filename")}
        if p not in missing_names and os.path.realpath(p) not in scene_itself
    )
    _c4d.write(
        out,
        {
            "app": "c4d",
            "ok": bool(ok),
            "scene_file": target if os.path.isfile(target) else None,
            "copied": copied,
            "missing": missing_names,
        },
    )


main()
