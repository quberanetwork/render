"""Shared helpers for the scripts that run inside Cinema 4D (c4dpy)."""

import json
import os
import sys

import c4d


def args():
    """Return (result path, options) from c4dpy's arguments."""
    argv = sys.argv[1:]
    if not argv:
        raise SystemExit("usage: c4dpy PROBE RESULT.json [OPTIONS-JSON]")
    options = json.loads(argv[1]) if len(argv) > 1 else {}
    return argv[0], options


def write(path, data):
    tmp = path + ".part"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, path)


def load(path):
    flags = c4d.SCENEFILTER_OBJECTS | c4d.SCENEFILTER_MATERIALS
    return c4d.documents.LoadDocument(path, flags, None)


def version():
    """Cinema 4D's version as text: 2027101 -> 2027.1.1."""
    v = c4d.GetC4DVersion()
    return "%d.%d.%d" % (v // 1000, v % 1000 // 100, v % 100)


def assets(doc, scene_path):
    """Every file the document uses, from Cinema 4D's own asset list, without the scene itself."""
    found = []
    c4d.documents.GetAllAssetsNew(doc, False, "", c4d.ASSETDATA_FLAG_NONE, found)
    out, seen = [], set()
    scene_path = os.path.realpath(scene_path)
    for asset in found:
        path = asset.get("filename") or ""
        if not path or os.path.realpath(path) == scene_path or path in seen:
            continue
        seen.add(path)
        owner = asset.get("owner")
        out.append(
            {
                "path": path,
                "exists": bool(asset.get("exists")),
                "owner": owner.GetName() if owner is not None else None,
            }
        )
    return out


def _walk(node):
    while node is not None:
        yield node
        for child in _walk(node.GetDown()):
            yield child
        node = node.GetNext()


def _shaders(shader):
    while shader is not None:
        yield shader
        for child in _shaders(shader.GetDown()):
            yield child
        shader = shader.GetNext()


def missing_plugins(doc):
    """Plugin ids used in the document that are not installed here."""
    seen = {}

    def note(node, kind):
        plugin = node.GetType()
        if plugin in seen or plugin < 1000000:
            return
        if c4d.plugins.FindPlugin(plugin) is None:
            seen[plugin] = {"id": plugin, "kind": kind, "name": node.GetName()}

    for obj in _walk(doc.GetFirstObject()):
        note(obj, "object")
        for tag in obj.GetTags():
            note(tag, "tag")
    for mat in doc.GetMaterials():
        note(mat, "material")
        for shader in _shaders(mat.GetFirstShader()):
            note(shader, "shader")
    rd = doc.GetActiveRenderData()
    vp = rd.GetFirstVideoPost()
    while vp is not None:
        note(vp, "video post")
        vp = vp.GetNext()
    return list(seen.values())
