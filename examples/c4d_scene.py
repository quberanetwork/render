"""Build a small Cinema 4D scene and save it: a textured cube, a camera and a light.

c4dpy examples/c4d_scene.py /absolute/path/OUT.c4d [options]

Options:
  --engine NAME_OR_ID  standard, physical, redshift, or a render engine plugin id
                       (default: standard)
  --missing            also use a texture file that does not exist
  --frames N           length of the scene (default 24)
"""

import argparse
import os
import sys

import c4d

ENGINES = {
    "standard": c4d.RDATA_RENDERENGINE_STANDARD,
    "physical": c4d.RDATA_RENDERENGINE_PHYSICAL,
    "redshift": getattr(c4d, "RDATA_RENDERENGINE_REDSHIFT", 1036219),
}


def checker(folder):
    os.makedirs(folder, exist_ok=True)
    bmp = c4d.bitmaps.BaseBitmap()
    bmp.Init(64, 64)
    for y in range(64):
        for x in range(64):
            v = 200 if (x // 8 + y // 8) % 2 else 60
            bmp.SetPixel(x, y, v, int(v * 0.85), int(v * 0.6))
    path = os.path.join(folder, "checker.png")
    bmp.Save(path, c4d.FILTER_PNG)
    return path


def material(doc, name, texture):
    mat = c4d.BaseMaterial(c4d.Mmaterial)
    mat.SetName(name)
    shader = c4d.BaseShader(c4d.Xbitmap)
    shader[c4d.BITMAPSHADER_FILENAME] = texture
    mat[c4d.MATERIAL_COLOR_SHADER] = shader
    mat.InsertShader(shader)
    doc.InsertMaterial(mat)
    return mat


def textured(doc, kind, name, mat):
    obj = c4d.BaseObject(kind)
    obj.SetName(name)
    doc.InsertObject(obj)
    tag = obj.MakeTag(c4d.Ttexture)
    tag[c4d.TEXTURETAG_MATERIAL] = mat
    return obj


def main():
    p = argparse.ArgumentParser(prog="c4d_scene.py")
    p.add_argument("out")
    p.add_argument("--engine", default="standard")
    p.add_argument("--missing", action="store_true")
    p.add_argument("--frames", type=int, default=24)
    o = p.parse_args(sys.argv[1:])
    out = os.path.abspath(o.out)
    folder = os.path.dirname(out)

    doc = c4d.documents.BaseDocument()
    doc.SetDocumentName(os.path.basename(out))
    textured(doc, c4d.Ocube, "Cube", material(doc, "Checker", checker(os.path.join(folder, "tex"))))
    if o.missing:
        lost = material(doc, "Lost", os.path.join(folder, "tex", "missing.png"))
        textured(doc, c4d.Osphere, "Sphere", lost)

    camera = c4d.BaseObject(c4d.Ocamera)
    camera.SetName("Camera")
    camera.SetAbsPos(c4d.Vector(0, 150, -600))
    doc.InsertObject(camera)
    view = doc.GetActiveBaseDraw()
    if view is not None:
        view.SetSceneCamera(camera)
    doc.InsertObject(c4d.BaseObject(c4d.Olight))

    rd = doc.GetActiveRenderData()
    engine = ENGINES[o.engine] if o.engine in ENGINES else int(o.engine)
    try:
        rd[c4d.RDATA_RENDERENGINE] = engine
    except AttributeError:
        # Cinema 4D refuses the id of an engine that is not installed here. Writing it into
        # the settings directly gives the file such a scene would have on another machine.
        rd.GetDataInstance().SetInt32(c4d.RDATA_RENDERENGINE, engine)
    rd[c4d.RDATA_XRES] = 1280
    rd[c4d.RDATA_YRES] = 720
    fps = doc.GetFps()
    doc.SetMaxTime(c4d.BaseTime(o.frames - 1, fps))
    rd[c4d.RDATA_FRAMESEQUENCE] = c4d.RDATA_FRAMESEQUENCE_MANUAL
    rd[c4d.RDATA_FRAMEFROM] = c4d.BaseTime(0, fps)
    rd[c4d.RDATA_FRAMETO] = c4d.BaseTime(o.frames - 1, fps)

    ok = c4d.documents.SaveDocument(doc, out, c4d.SAVEDOCUMENTFLAGS_NONE, c4d.FORMAT_C4DEXPORT)
    print("%s %s engine=%s" % ("SAVED" if ok else "FAILED", out, rd[c4d.RDATA_RENDERENGINE]))
    if not ok:
        sys.exit(1)


main()
