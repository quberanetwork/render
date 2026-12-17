"""Inside Cinema 4D: describe a .c4d scene as JSON.

c4dpy c4d_check.py OUT.json '{"file": "/absolute/path/scene.c4d"}'
"""

import os
import sys

import c4d

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _c4d  # noqa: E402

SEQUENCES = {
    c4d.RDATA_FRAMESEQUENCE_MANUAL: "manual",
    c4d.RDATA_FRAMESEQUENCE_CURRENTFRAME: "current frame",
    c4d.RDATA_FRAMESEQUENCE_ALLFRAMES: "all frames",
    c4d.RDATA_FRAMESEQUENCE_PREVIEWRANGE: "preview range",
    c4d.RDATA_FRAMESEQUENCE_CUSTOM: "custom",
}


def frame_range(doc, rd):
    fps = doc.GetFps()
    mode = rd[c4d.RDATA_FRAMESEQUENCE]
    if mode == c4d.RDATA_FRAMESEQUENCE_CURRENTFRAME:
        start = end = doc.GetTime().GetFrame(fps)
    elif mode == c4d.RDATA_FRAMESEQUENCE_ALLFRAMES:
        start, end = doc.GetMinTime().GetFrame(fps), doc.GetMaxTime().GetFrame(fps)
    elif mode == c4d.RDATA_FRAMESEQUENCE_PREVIEWRANGE:
        start, end = doc.GetLoopMinTime().GetFrame(fps), doc.GetLoopMaxTime().GetFrame(fps)
    else:
        start, end = rd[c4d.RDATA_FRAMEFROM].GetFrame(fps), rd[c4d.RDATA_FRAMETO].GetFrame(fps)
    step = max(1, rd[c4d.RDATA_FRAMESTEP] or 1)
    return start, end, step, SEQUENCES.get(mode, str(mode))


def main():
    out, o = _c4d.args()
    path = o["file"]
    doc = _c4d.load(path)
    if doc is None:
        _c4d.write(out, {"error": "Cinema 4D could not open the file"})
        return
    rd = doc.GetActiveRenderData()
    start, end, step, mode = frame_range(doc, rd)
    bd = doc.GetRenderBaseDraw()
    camera = bd.GetSceneCamera(doc) if bd is not None else None
    files = _c4d.assets(doc, path)
    scene = {
        "name": rd.GetName(),
        "engine_id": rd[c4d.RDATA_RENDERENGINE],
        "engine_source": "file",
        "frame_start": start,
        "frame_end": end,
        "frame_step": step,
        "frame_mode": mode,
        "frames": len(range(start, end + 1, step)),
        "fps": rd[c4d.RDATA_FRAMERATE],
        "resolution": [rd[c4d.RDATA_XRES], rd[c4d.RDATA_YRES]],
        "percentage": 100,
        "camera": camera.GetName() if camera is not None else "editor camera",
        "output": {
            "format": rd[c4d.RDATA_FORMAT],
            "path": rd[c4d.RDATA_PATH],
            "save": bool(rd[c4d.RDATA_SAVEIMAGE]),
            "video": False,
        },
    }
    _c4d.write(
        out,
        {
            "app": "c4d",
            "app_version": _c4d.version(),
            "file": path,
            "file_size": os.path.getsize(path),
            "active_scene": scene["name"],
            "scenes": [scene],
            "files": [
                {"kind": "asset", "owner": f["owner"], "path": f["path"], "exists": f["exists"]}
                for f in files
            ],
            "packed_files": 0,
            "missing_plugins": _c4d.missing_plugins(doc),
        },
    )


main()
