# SPDX-FileCopyrightText: 2026 Qubera
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Inside Blender: turn a 3D file from another program into one .blend that is ready to render.

blender --background --factory-startup -noaudio --disable-autoexec --offline-mode
        --python blender_convert.py -- REPORT.json OPTIONS

OPTIONS is JSON, or the path of a file with JSON:
  file    a USD, FBX, glTF, Alembic, OBJ, PLY or STL file, a folder with one, or a .zip of it
  blend   where the .blend goes
  folder  nothing outside this folder is read; the folder of the file when left out
  outside  true: a path in the file may lead to anywhere on this computer. For your own files only
  textures  one more folder to search, by name, for pictures that are not where the file says
  camera  the name of the camera to film with, or "new" for one that shows the whole model
  animation  the name of the animation to play, when the file has more than one
  resolution  [width, height] of the film, so that a camera that is added shows all of the model
  facts_only  only look: no .blend, and nothing that takes long
  seconds  stop when it takes longer than this; an hour when left out

The .blend holds everything: pictures are packed, and movement becomes keyframes, shape keys or a
packed bake, so it renders the same on every computer. The report tells what was found, what was
added and what looks different. A file that cannot be used gives {"error": "one sentence",
"code": "unreadable", "no_shapes", "too_big", "no_camera" or "no_animation"}.

It needs one other file of this project: turns.py, beside this one or in the folder above.
"""

import base64
import faulthandler
import importlib.util
import itertools
import json
import math
import mmap
import os
import re
import shutil
import struct
import sys
import tempfile
import time
import traceback
import urllib.parse
import zipfile
import zlib

import bpy
import numpy as np
from mathutils import Euler, Matrix, Vector

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path += [HERE, os.path.dirname(HERE)]
from turns import angles_per_frame, shortest_way  # noqa: E402

KINDS = {
    ".usd": "USD", ".usda": "USD", ".usdc": "USD", ".usdz": "USD", ".fbx": "FBX", ".glb": "glTF",
    ".gltf": "glTF", ".abc": "Alembic", ".obj": "OBJ", ".ply": "PLY", ".stl": "STL",
}
PICTURES = {
    ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".exr", ".hdr", ".tga", ".bmp", ".webp", ".psd",
    ".dds", ".jp2", ".tx", ".gif", ".sgi", ".rgb", ".cin", ".dpx",
}
VERSION = 11
MAX_BYTES = 4 * 2 ** 30  # of a scene with everything beside it
MAX_FILES = 20000
MAX_FRAMES = 100000
MAX_KEYS = 20000000  # that we add to the curves of one file
MAX_BAKE = 3 * 2 ** 30  # bytes of moving points that go into one .blend
SAMPLES = 256
OTHER_FILE = "Save your scene as USD or FBX, then use that file."
NO_SHAPE = "the mesh is missing from this file, so include it and export again"


class Refuse(Exception):
    """This file cannot become a scene. The text is one sentence for the person who sent it, and
    the code is the kind of sentence: unreadable, no_shapes, too_big, no_camera or
    no_animation."""

    def __init__(self, text, code="unreadable"):
        super().__init__(text)
        self.code = code


# Report ------------------------------------------------------------------------------------


class Report:
    """What the file holds, what was added, and what looks different."""

    def __init__(self):
        self.facts = {"converter": VERSION, "format": None, "program": None,
                      "program_version": None}
        self.cameras = self.lamps = self.colored = 0
        self.sizes = {}  # width and height of the film, by the name of the camera
        self.filmed = None  # the name of the camera that the file marks for the film
        self.wanted = None  # the name of the animation that was asked for
        self.film = None  # the width and height that were asked for
        self.quick = False  # only a look at the file, without a .blend
        self.space = None  # the colors that the program worked in, when they are not Blender's
        self.files, self.added, self.lost, self.notes = [], [], [], []
        self.pictures, self.places, self.raised = {}, [], []

    def file(self, kind, path, exists):
        """A file that the scene needs beside it."""
        entry = {"kind": kind, "path": path, "exists": exists}
        if entry not in self.files:
            self.files.append(entry)

    def say(self, where, text):
        lines = getattr(self, where)
        if text not in lines:
            lines.append(text)

    def picture(self, name, material):
        """A picture that is not there, and the material that has a plain color instead."""
        self.pictures.setdefault(name or "", []).append(material)

    def picture_at(self, owner, only=False):
        """The name of a missing picture, by the material in whose part of the file it stands."""
        plain = re.sub(r"\.\d{3}$", "", owner)
        for name, parts in self.places:
            if owner in parts or plain in parts:
                self.places.remove((name, parts))
                return name
        return self.places.pop(0)[0] if self.places and not only else None

    def data(self):
        lost = list(self.lost)
        if self.pictures:
            named = [short(name) for name in self.pictures if name]
            held = list(dict.fromkeys(m for owners in self.pictures.values() for m in owners if m))
            lost.append("%s%s, with %s in %s place" % (
                "texture " + named[0] if len(named) == len(self.pictures) == 1 else
                "%s (%s)" % (count(len(named), "texture"), names(named)) if named else
                "a texture without a name" if len(self.pictures[""]) == 1 else
                "%d textures without a name" % len(self.pictures[""]),
                " of material " + short(held[0]) if len(held) == 1 else
                " of %d materials (%s)" % (len(held), names(held)) if held else "",
                "a plain color" if len(named) < 2 else "plain colors",
                "its" if len(named) < 2 else "their"))
        return dict(self.facts, files=self.files, added=self.added, lost=lost, notes=self.notes)


def short(name, most=48):
    """A name from a file, which can be anything: on one line, and not too long."""
    name = " ".join("".join(c if c.isprintable() else " " for c in str(name)).split())
    return name if len(name) <= most else name[:most - 1] + "\u2026"


def names(items, most=3):
    """'Glass, Gold and 4 more'."""
    items = [short(item) for item in items]
    if len(items) > most:
        return "%s and %d more" % (", ".join(items[:most]), len(items) - most)
    return " and ".join(filter(None, [", ".join(items[:-1]), items[-1]])) if items else ""


def count(number, word):
    return "%d %s%s" % (number, word, "" if number == 1 else "s")


# Files -------------------------------------------------------------------------------------


BESIDE = {"textures", "texture", "tex", "maps", "images", "sourceimages"}


class Folder:
    """The one folder that a file may read from. With OPEN a path in the file may lead to anywhere,
    and a search by name also looks in a folder with textures beside this one. TEXTURES is another
    folder to search, before the others."""

    def __init__(self, path, open=False, textures=None):
        self.root, self.open = os.path.realpath(path), open
        self.textures = os.path.realpath(textures) if textures else None
        self.names = None

    def holds(self, path):
        if self.open:
            return True
        real = os.path.realpath(path)
        return any(real == place or real.startswith(place.rstrip(os.sep) + os.sep)
                   for place in (self.root, self.textures) if place)

    def find(self, path, base=None):
        """The file that PATH means, or None. A path from another computer leads to the file in
        here that ends the same way."""
        path = path.strip().replace("\\", "/")
        if path.lower().startswith("file:"):
            path = urllib.parse.unquote(urllib.parse.urlsplit(path).path)
        if not path or "\0" in path:
            return None
        there = os.path.normpath(os.path.join(base or self.root, path))
        if self.holds(there) and os.path.isfile(there):
            return there
        wanted = [part.lower() for part in path.split("/") if part not in ("", ".", "..")]
        if not wanted:
            return None
        stem = os.path.splitext(wanted[-1])[0]

        def same_end(other):
            parts = [part.lower() for part in os.path.relpath(other, root).split(os.sep)]
            same = 0
            while same < min(len(parts), len(wanted)) and parts[-1 - same] == wanted[-1 - same]:
                same += 1
            return -same, len(parts), other

        for root, files in self._index():
            found = files.get(wanted[-1]) or [
                other for name, others in files.items()
                if os.path.splitext(name)[0] == stem and _is_picture(name) and _is_picture(path)
                for other in others]
            if found:
                return min(found, key=same_end)
        return None

    def places(self):
        """The folders where a search by name looks: those in the first list go first."""
        above, places = os.path.dirname(self.root), [self.root]
        if self.open and os.access(above, os.R_OK):  # often source/ with textures/ beside it
            beside = (os.path.join(above, name) for name in sorted(os.listdir(above))
                      if name.lower() in BESIDE)
            places += [path for path in beside if path != self.root and os.path.isdir(path)]
        return [[self.textures], places] if self.textures else [places]

    def _index(self):
        """For each of those lists its first folder, and all the files by their names."""
        if self.names is None:
            self.names = []
            for places in self.places():
                files = {}
                for path in (path for place in places for path in walk(place)):
                    if self.holds(path) and os.path.isfile(path):
                        files.setdefault(os.path.basename(path).lower(), []).append(path)
                self.names.append((places[0], files))
        return self.names

    def every_file(self):
        return [path for _, files in self._index() for paths in files.values() for path in paths]


def _is_picture(path):
    return os.path.splitext(path)[1].lower() in PICTURES


def walk(folder):
    """Every file in a folder, in a fixed order."""
    seen = 0
    for here, folders, files in os.walk(folder):
        folders[:] = sorted(name for name in folders if name != "__MACOSX")
        for name in sorted(files):
            seen += 1
            if seen > MAX_FILES:
                return
            if not name.startswith("._"):
                yield os.path.join(here, name)


def unzip(path, folder):
    """Unpack a .zip into an empty folder. Nothing in it can leave that folder."""
    try:
        archive = zipfile.ZipFile(path)
        entries = [entry for entry in archive.infolist() if not entry.is_dir()]
    except (zipfile.BadZipFile, OSError, ValueError):
        raise Refuse("the .zip is damaged, so make it again")
    if len(entries) > MAX_FILES:
        raise Refuse("the .zip holds %d files, and %d is the most" % (len(entries), MAX_FILES),
                     "too_big")
    left = MAX_BYTES
    if sum(entry.file_size for entry in entries) > left:
        raise Refuse("the .zip holds more than %d GB" % (MAX_BYTES >> 30), "too_big")
    for entry in entries:
        parts = [part for part in re.split(r"[\\/]+", entry.filename) if part not in ("", ".")]
        if entry.flag_bits & 1:
            raise Refuse("this .zip has a password, so make an open one")
        if ".." in parts or entry.filename[:1] in "/\\" or not parts or ":" in parts[0]:
            raise Refuse("the .zip holds a file that belongs outside it: %s" % short(
                entry.filename))
        is_link = (entry.external_attr >> 16) & 0o170000 == 0o120000
        if is_link or parts[0] == "__MACOSX" or parts[-1].startswith("._"):
            continue
        target = os.path.join(folder, *parts)
        try:
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with archive.open(entry) as packed, open(target, "wb") as out:
                while True:  # count what comes out: a .zip can lie about the size
                    data = packed.read(1 << 20)
                    left -= len(data)
                    if left < 0:
                        raise Refuse("the .zip holds more than %d GB" % (MAX_BYTES >> 30),
                                     "too_big")
                    if not data:
                        break
                    out.write(data)
        except (zipfile.BadZipFile, NotImplementedError, RuntimeError, EOFError, OSError,
                ValueError) as error:
            raise Refuse("%s in the .zip is damaged, so make the .zip again (%s)" % (
                short(entry.filename), short(error)))


def pick_scene(folder):
    """The scene in a folder: the one nearest to the top that no other one uses."""
    paths = list(walk(folder))
    scenes = [path for path in paths if os.path.splitext(path)[1].lower() in KINDS]
    if not scenes:
        raise Refuse(OTHER_FILE)
    order = list(dict.fromkeys(KINDS.values()))
    top = min(path.count(os.sep) for path in scenes)
    scenes = [path for path in scenes if path.count(os.sep) == top]
    used = set()
    for path in scenes:
        if KINDS[os.path.splitext(path)[1].lower()] == "USD":
            used.update(usd_layers_of(path))
    scenes = [path for path in scenes if os.path.realpath(path) not in used] or scenes

    def rank(path):
        stem, ending = os.path.splitext(os.path.basename(path).lower())
        return (order.index(KINDS[ending]), stem != os.path.basename(folder).lower(),
                -os.path.getsize(path), path)

    return min(scenes, key=rank)


def kind_of(path):
    """What a file is, from its first bytes. The name is only asked when those say nothing."""
    ending = os.path.splitext(path)[1].lower()
    size = os.path.getsize(path)
    if not size:
        raise Refuse("the file is empty, so export it again")
    if size > MAX_BYTES:
        raise Refuse("the file is %.1f GB, and %d GB is the most" % (
            size / 2 ** 30, MAX_BYTES >> 30), "too_big")
    with open(path, "rb") as f:
        head = f.read(4096)
    text = head.lstrip(b"\xef\xbb\xbf \t\r\n")
    for start, kind in ((b"PXR-USDC", ".usdc"), (b"#usda", ".usda"), (b"Kaydara FBX", ".fbx"),
                        (b"; FBX", ".fbx"), (b"glTF", ".glb"), (b"Ogawa", ".abc"),
                        (b"ply", ".ply"), (b"\x89HDF", "hdf5"), (b"BLENDER", "blend"),
                        (b"\x28\xb5\x2f\xfd", "blend"), (b"PK\x03\x04", "zip")):
        if text.startswith(start):
            break
    else:
        kind = None
    if kind is None and text.startswith(b"{") and ending in (".gltf", ".json"):
        kind = ".gltf"
    if kind is None and ending == ".fbx" and re.search(rb"FBXHeaderExtension", head):
        kind = ".fbx"
    if kind == "zip" and ending != ".zip":
        first = first_in_zip(path).lower()
        kind = ".usdz" if first.endswith((".usd", ".usda", ".usdc")) else "zip"
    if kind is None and ending == ".stl":
        triangles = struct.unpack("<I", head[80:84])[0] if len(head) >= 84 else -1
        if text.startswith(b"solid") or size >= 84 + 50 * triangles > 0:
            kind = ".stl"
    if kind is None and ending == ".obj" and b"\0" not in head:
        kind = ".obj"
    if kind == "hdf5":
        raise Refuse("save this Alembic file again in the Ogawa form, then use that file")
    if kind == "blend":
        raise Refuse("this is a Blender scene already")
    if kind is None and re.match(rb"<(!doctype )?html", text[:20].lower()):
        raise Refuse("this is a web page, so download the file itself")
    if kind is None:
        raise Refuse("the file is damaged, so save it again" if ending in KINDS else OTHER_FILE)
    return kind


def first_in_zip(path):
    """The name of the first file in a .zip."""
    try:
        with zipfile.ZipFile(path) as archive:
            return next(iter(archive.namelist()), "")
    except (zipfile.BadZipFile, OSError, ValueError):
        raise Refuse("the file is damaged, so save it again")


# Programs ----------------------------------------------------------------------------------

# How the programs write their own name, and the name that people know. Order matters.
PROGRAMS = (
    (r"3ds ?max", "3ds Max"), (r"cinema ?4d|\bc4d|maxon", "Cinema 4D"),
    (r"motionbuilder", "MotionBuilder"), (r"houdini|side ?effects|sidefx", "Houdini"),
    (r"unreal|\bue[45]\b", "Unreal Engine"), (r"\bmaya\b", "Maya"), (r"sketchup", "SketchUp"),
    (r"rhino", "Rhino"), (r"blender|khronos gltf blender", "Blender"), (r"zbrush", "ZBrush"),
    (r"substance (3d )?(painter|designer|stager|modeler|sampler)", "Substance 3D"),
    (r"marvelous", "Marvelous Designer"), (r"\bclo\b|clo3d", "CLO"), (r"\bmodo\b", "Modo"),
    (r"keyshot", "KeyShot"), (r"revit", "Revit"), (r"solidworks", "SolidWorks"),
    (r"fusion", "Fusion"), (r"omniverse|omni\.|\bomni_layer\b", "NVIDIA Omniverse"),
    (r"unity", "Unity"), (r"realitycomposer|reality composer", "Reality Composer"),
    (r"usdzconvert", "usdzconvert"), (r"sketchfab", "Sketchfab"), (r"mixamo", "Mixamo"),
    (r"character creator|iclone", "iClone"), (r"daz", "Daz Studio"), (r"lightwave", "LightWave"),
    (r"godot", "Godot"), (r"three\.js", "three.js"), (r"polycam", "Polycam"), (r"nuke", "Nuke"),
    (r"katana", "Katana"), (r"gaffer", "Gaffer"), (r"nomad", "Nomad Sculpt"),
)


def program_in(text, version=None):
    """(name, version) of the program that a text names, or (None, None)."""
    for pattern, name in PROGRAMS:
        found = re.search(pattern, text, re.IGNORECASE)
        if found:
            if version is None:
                after = re.match(r"([^\d]{0,24}?)v?(\d+(?:\.\d+){0,3})", text[found.end():])
                version = after[2] if after and not re.search(r"gltf|export", after[1], re.I) else (
                    None)
            if version and re.search(r"gltf blender", text, re.IGNORECASE):
                version = ".".join(version.split(".")[:2])  # the rest is of the part that wrote it
            if version and name in ("Maya", "3ds Max", "MotionBuilder"):
                year = re.match(r"(20\d\d)(\d\d)?", version)  # 202001 is 2020.1
                part = int(year[2] or 0) if year else 0
                version = year and year[1] + (".%d" % part if part else "")
            return name, version
    return None, None


# FBX ---------------------------------------------------------------------------------------


class Node:
    """One entry of an FBX file: its name, its values, and what is inside it."""

    __slots__ = ("name", "values", "places", "inside", "span", "edges")

    def __init__(self, name):
        self.name, self.values, self.places, self.inside = name, [], [], []
        self.span = None  # where the inside stands in the file, when it was not read
        self.edges = None  # where all of it stands, in the binary form

    def all(self, name):
        return [node for node in self.inside if node.name == name]

    def get(self, *path):
        node = self
        for name in path:
            node = next((other for other in node.inside if other.name == name), None)
            if node is None:
                return None
        return node

    def value(self, *path):
        node = self.get(*path)
        return node.values[0] if node and node.values else None

    def properties(self):
        """The settings of an object: {"Intensity": [100.0], ...}."""
        found = {}
        for holder in self.inside:
            if holder.name in ("Properties70", "Properties60"):
                skip = 4 if holder.name == "Properties70" else 3
                for entry in holder.inside:
                    if entry.values:
                        found[entry.values[0]] = entry.values[skip:]
        return found


# Long lists of numbers, which Blender reads itself.
FBX_HEAVY = {"Geometry", "AnimationCurve", "AnimationCurveNode", "Deformer", "Pose", "Shape"}


def read_fbx(path):
    """The entries of an FBX file, without the long lists in it. Raises ValueError."""
    with open(path, "rb") as f:
        data = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
        try:
            if data[:18] == b"Kaydara FBX Binary":
                return _read_fbx_binary(data)
            return _read_fbx_text(data[:])
        except (struct.error, IndexError, RecursionError) as error:
            raise ValueError(str(error))
        finally:
            data.close()


def _read_fbx_binary(data):
    version = struct.unpack_from("<I", data, 23)[0]
    head, size = ("<QQQB", 25) if version >= 7500 else ("<IIIB", 13)
    single = {b"Y": ("<h", 2), b"C": ("<?", 1), b"B": ("<?", 1), b"I": ("<i", 4), b"F": ("<f", 4),
              b"D": ("<d", 8), b"L": ("<q", 8)}

    def read(place, stop, depth):
        found = []
        while place + size <= stop:
            end, values, _, length = struct.unpack_from(head, data, place)
            if end == 0:
                break
            if end <= place or end > len(data) or depth > 64:
                raise ValueError("an entry runs past the end")
            node = Node(data[place + size:place + size + length].decode("utf-8", "replace"))
            node.edges = place, end
            place += size + length
            found.append(node)
            for _ in range(values):
                kind = data[place:place + 1]
                place += 1
                if kind in single:
                    form, step = single[kind]
                    node.values.append(struct.unpack_from(form, data, place)[0])
                    node.places.append(None)
                    place += step
                elif kind in (b"S", b"R"):
                    step = struct.unpack_from("<I", data, place)[0]
                    text = data[place + 4:place + 4 + step] if kind == b"S" else b""
                    node.values.append(text.decode("utf-8", "replace"))
                    node.places.append((place + 4, step, kind == b"S"))
                    place += 4 + step
                elif kind in (b"f", b"d", b"l", b"i", b"b"):
                    _, _, step = struct.unpack_from("<III", data, place)
                    node.values.append(None)
                    node.places.append(None)
                    place += 12 + step if struct.unpack_from("<I", data, place + 4)[0] else (
                        12 + struct.unpack_from("<I", data, place)[0] * {
                            b"f": 4, b"d": 8, b"l": 8, b"i": 4, b"b": 1}[kind])
                else:
                    raise ValueError("an unknown kind of value")
            if node.name in FBX_HEAVY and depth:
                node.span = place, end
            elif place < end:
                node.inside = read(place, end, depth + 1)
            place = end
        return found

    root = Node("")
    root.values = [version]
    root.inside = read(27, len(data), 0)
    return root


def _read_fbx_text(data):
    """The same for the text form. Strings keep the place where they stand in the file."""
    root = Node("")
    found = re.search(rb"FBX\s+(\d+)\.(\d+)", data[:200])
    root.values = [int(found[1]) * 1000 + int(found[2]) * 100 if found else 0]
    stack, heavy, began = [root], 0, 0
    entry = re.compile(rb"\s*([A-Za-z_][\w|]*)\s*:(.*)", re.DOTALL)
    value = re.compile(rb'"([^"]*)"|([^,{}\s"]+)')
    place = 0
    for line in data.splitlines(keepends=True):
        start, place = place, place + len(line)
        text = line.split(b";", 1)[0] if b'"' not in line else line
        opens = text.rstrip().endswith(b"{")
        if heavy:
            heavy += opens - (text.strip() == b"}")
            if not heavy:
                stack[-1].inside[-1].span = began, start
            continue
        if text.strip() == b"}":
            if len(stack) > 1:
                stack.pop()
            continue
        match = entry.match(text)
        if not match:
            continue
        node = Node(match[1].decode())
        for item in value.finditer(match[2]):
            if item[1] is not None:
                node.values.append(item[1].decode("utf-8", "replace"))
                node.places.append((start + match.start(2) + item.start(1), len(item[1]), True))
            else:
                try:
                    number = float(item[2])
                    node.values.append(int(number) if number == int(number) else number)
                except (ValueError, OverflowError):
                    node.values.append(item[2].decode("utf-8", "replace"))
                node.places.append(None)
        stack[-1].inside.append(node)
        if opens:
            if node.name in FBX_HEAVY and len(stack) > 1:
                heavy, began = 1, place
            else:
                stack.append(node)
    return root


def fbx_lists(path, node):
    """The long lists of numbers inside one entry of an FBX file: {"KeyTime": [...], ...}."""
    found = {}
    with open(path, "rb") as f:
        head = f.read(27)
        f.seek(node.span[0])
        data = f.read(node.span[1] - node.span[0])
    if head[:18] != b"Kaydara FBX Binary":
        for name, numbers in re.findall(rb"(\w+)\s*:\s*\*\d+\s*\{\s*a\s*:([^}]*)\}", data):
            found[name.decode()] = np.array(numbers.replace(b"\n", b"").split(b","), float)
        return found
    form, size = ("<QQQB", 25) if struct.unpack("<I", head[23:27])[0] >= 7500 else ("<IIIB", 13)
    place = 0
    while place + size <= len(data):
        end, values, _, length = struct.unpack_from(form, data, place)
        if not end:
            break
        name = data[place + size:place + size + length].decode("utf-8", "replace")
        start = place + size + length
        kind = {b"l": "<i8", b"f": "<f4", b"d": "<f8", b"i": "<i4"}.get(data[start:start + 1])
        if values and kind:
            _, packed, long = struct.unpack_from("<III", data, start + 1)
            numbers = data[start + 13:start + 13 + long]
            found[name] = np.frombuffer(zlib.decompress(numbers) if packed else numbers[:len(
                numbers) - len(numbers) % np.dtype(kind).itemsize], kind)
        place = end - node.span[0]
    return found


def fbx_name(node):
    """The name of an object: 'Lamp' from 'Lamp\\0\\1Model' or 'Model::Lamp'."""
    for value in node.values[:2]:
        if isinstance(value, str):
            return value.split("\0")[0].split("::")[-1]
    return ""


def fbx_program(root):
    for where in (("FBXHeaderExtension", "SceneInfo"), ("SceneInfo",)):
        info = root.get(*where)
        found = info.properties() if info else {}
        for who in ("Original", "LastSaved"):
            name = " ".join(str(value) for value in found.get(who + "|ApplicationName") or [])
            version = " ".join(str(v) for v in found.get(who + "|ApplicationVersion") or [])
            number = re.search(r"\d+(\.\d+)*", version)
            if name.strip():
                known = program_in(name, number and number[0])
                return known if known[0] else (short(name, 40), number and number[0])
    return program_in(str(root.value("Creator") or root.value("FBXHeaderExtension", "Creator")
                          or ""))


def prepare_fbx(path, folder, work, report):
    """A copy of the FBX file whose pictures have short names, so that Blender looks nowhere else.
    Materials that change are cut loose, because Blender stops for good on a color of which one
    part stays the same: fbx_fades() does them. Returns the path and what is known about it."""
    try:
        root = read_fbx(path)
    except ValueError:
        raise Refuse("the FBX file is damaged or locked, so export it again")
    if not root.inside:
        raise Refuse("the FBX file is damaged or empty, so export it again")
    program, version = fbx_program(root)
    report.facts.update(program=program, program_version=version)
    target = os.path.join(work, "scene.fbx")
    shutil.copyfile(path, target)
    pictures, tokens = {}, {}
    base = os.path.dirname(path)
    objects = root.get("Objects") or Node("")
    with open(target, "r+b") as copy:
        for node in objects.all("Texture") + objects.all("Video"):
            named = [item for item in node.inside
                     if item.name.lower() in ("filename", "relativefilename") and item.values]
            texts = [str(item.values[0]) for item in named if str(item.values[0]).strip()]
            settings = node.properties()
            texts += [str(settings["Path"][0])] if settings.get("Path") else []
            if not texts:
                continue
            content = node.get("Content")
            inside = bool(content and content.places and content.places[0]
                          and content.places[0][1])
            found = next(filter(None, (folder.find(text, base) for text in texts)), None)
            original = re.split(r"[\\/]", texts[0].rstrip("\\/"))[-1]
            token = tokens.setdefault(original.lower() + "|" + (found or ""),
                                      "qr%04d" % len(tokens))
            known = pictures.setdefault(token, {"name": original, "path": found, "inside": False})
            known["inside"] = known["inside"] or inside
            places = [item.places[0] for item in named if item.places and item.places[0]]
            for block in node.inside:
                if block.name.startswith("Properties"):
                    for entry in block.inside:
                        if entry.values and entry.values[0] in ("Path", "RelPath"):
                            places += [p for p in entry.places[1:] if p and p[1] > 8]
            for place, length, _ in places:
                if length:  # the same length, so that everything else keeps its place
                    copy.seek(place)
                    copy.write((token + "-" * length)[:length].encode())
        materials = {node.values[0] for node in objects.all("Material") if node.values}
        movers = {node.values[0] for node in objects.all("AnimationCurveNode") if node.values}
        for link in (root.get("Connections") or Node("")).inside:
            if len(link.values) > 3 and link.values[1] in movers and link.values[2] in materials:
                place, length, _ = link.places[3] or (0, 0, 0)
                copy.seek(place)
                copy.write(b"-" * length)
    fbx_fill(root, path, target)
    facts = {"root": root, "pictures": pictures}
    return target, facts


def fbx_curve(lists, second, at, held=False):
    """What a curve of an FBX file says at some moments, in seconds. From one key to the next it is
    held, goes straight, or bends. The bend was drawn by hand, or follows from the keys around it.
    The numbers are those of the format: 2 held, 4 straight, 0x200 three settings, 0x400 by hand."""
    times = np.asarray(lists.get("KeyTime", ()), float) / second
    values = np.asarray(lists.get("KeyValueFloat", ()), float)
    size = len(times)
    if not size or size != len(values):
        return None
    if size == 1:
        return np.full(len(at), values[0])
    about = np.asarray(lists.get("KeyAttrDataFloat", ()), float)
    count = np.asarray(lists.get("KeyAttrRefCount", ()), np.int64)
    flags = np.asarray(lists.get("KeyAttrFlags", ()), np.int64)
    if len(flags) and len(count) == len(flags) and len(about) == 4 * len(flags) and (
            count.min() >= 0 and count.sum() == size):
        flags, about = np.repeat(flags, count), np.repeat(about.reshape(-1, 4), count, axis=0)
    else:
        flags, about = np.full(size, 0x6108), np.zeros((size, 4))
    flags, about = np.full(size, 2) if held else flags, np.nan_to_num(about)
    # How far the handles of a bend reach: two small numbers, packed in one.
    packed = np.where(np.abs(about[:, 2]) >= 1, about[:, 2], 0).astype(np.int64).astype(np.int32)
    packed = np.where(packed, packed, about[:, 2].astype(np.float32).view(np.int32))
    reach = np.clip(np.ascontiguousarray(packed).view(np.int16).reshape(-1, 2) / 9999, 1e-3, 1)
    after = np.where(flags & 0x1000000, reach[:, 0], 1 / 3)
    before = np.full(size, 1 / 3)
    before[1:] = np.where(flags[:-1] & 0x2000000, reach[:-1, 1], 1 / 3)
    # How steep the curve is where it comes in, and where it goes out.
    wide = np.maximum(np.diff(times), 1e-9)
    slope = np.diff(values) / wide
    come, go = np.zeros(size), about[:, 0].copy()
    come[1:] = about[:-1, 1]
    lean = np.zeros(size)
    lean[1:-1] = (values[2:] - values[:-2]) / np.maximum(times[2:] - times[:-2], 1e-9)
    if size > 2:  # it does not go past its neighbors
        side = np.where(lean[1:-1] < 0, -1.0, 1.0)
        most = np.minimum(np.maximum(side * slope[:-1] / before[1:-1], 0),
                          np.maximum(side * slope[1:] / after[1:-1], 0))
        kept = flags[1:-1] & 0x5000 > 0
        lean[1:-1] = np.where(kept, side * np.minimum(np.abs(lean[1:-1]), most), lean[1:-1])
    for end, near in ((0, 0), (-1, -1)):
        lean[end] = 0 if flags[end] & 0x5000 else slope[near]
    auto = (flags & 8 > 0) & (flags & 0x600 == 0)
    come, go = np.where(auto, lean, come), np.where(auto, lean, go)
    left, right = np.r_[slope[0], slope], np.r_[slope, slope[-1]]
    three = (flags & 8 > 0) & (flags & 0x600 == 0x200)
    tight, broken, lop = about[:, 0], about[:, 1], about[:, 2]
    half = (1 - tight) / 2
    come = np.where(three, half * ((1 + lop) * (1 - broken) * left
                                   + (1 - lop) * (1 + broken) * right), come)
    go = np.where(three, half * ((1 + lop) * (1 + broken) * left
                                 + (1 - lop) * (1 - broken) * right), go)
    n = np.clip(np.searchsorted(times, at + 1e-6, "right") - 1, 0, size - 2)
    x = np.clip((at - times[n]) / wide[n], 0, 1)
    start, stop, one, two = values[n], values[n + 1], after[n], 1 - before[n + 1]
    low, high = np.zeros(len(at)), np.ones(len(at))
    for _ in range(40):  # the place along the bend that lies above this moment
        u = (low + high) / 2
        early = 3 * (1 - u) ** 2 * u * one + 3 * (1 - u) * u ** 2 * two + u ** 3 < x
        low, high = np.where(early, u, low), np.where(early, high, u)
    u = (low + high) / 2
    bent = ((1 - u) ** 3 * start + 3 * (1 - u) ** 2 * u * (start + go[n] * wide[n] * one)
            + 3 * (1 - u) * u ** 2 * (stop - come[n + 1] * wide[n] * (1 - two)) + u ** 3 * stop)
    done = at >= times[n + 1] - 1e-6
    stays = np.where(done | (flags[n] & 0x100 > 0) & (at > times[n] + 1e-6), stop, start)
    found = np.where(flags[n] & 2, stays, np.where(flags[n] & 4, start + (stop - start) * x, bent))
    return np.where(at <= times[0], values[0], np.where(at >= times[-1], values[-1], found))


def fbx_fill(root, path, target):
    """Some programs look at a moving thing only where that has keys, and go straight from one to
    the next. A wheel with a key for each full turn then stands still, and nothing starts slowly. So
    in our copy of the file, curves with few keys get one on every frame."""
    objects, rate, second = root.get("Objects"), fbx_rate(root) or 30, fbx_second(root)
    curves = {node.values[0]: node for node in objects.all("AnimationCurve")
              if node.values and node.span} if objects else {}
    links = list(fbx_links(root)) if curves else ()
    turning = {child for child, _, what in links if str(what).endswith("Rotation")}
    turning = {child for child, parent, _ in links if parent in turning}
    fuller, room = {}, MAX_KEYS
    for number, node in curves.items():
        lists = fbx_lists(path, node)
        times = np.asarray(lists.get("KeyTime", ()), float) / second
        values = np.asarray(lists.get("KeyValueFloat", ()), float)
        if len(times) < 2 or len(times) != len(values) or not (np.diff(times) > 0).all():
            continue
        turns, way = number in turning, np.diff(values)
        whole = np.ceil(times[1:] * rate - 0.01) - np.floor(times[:-1] * rate + 0.01) > 1
        if not whole.any() or np.ptp(times) * rate > MAX_FRAMES:
            continue  # there is a key on every frame
        # What the file says from key to key, and what is seen with only those keys. Two with the
        # same value can still have a bend between them.
        tenths = times[:-1, None] + np.diff(times)[:, None] * np.linspace(0, 1, 11)
        said = fbx_curve(lists, second, tenths.ravel()).reshape(tenths.shape)
        if turns:
            way = shortest_way(way)
        seen = values[:-1, None] + way[:, None] * np.linspace(0, 1, 11)
        small = 1e-5 * np.ptp(said)
        needs = whole & ((np.abs(said - seen).max(axis=1) > small) | (
            turns & (np.ptp(said, axis=1) > small)))
        if not needs.any():
            continue
        extra = []
        for n in np.flatnonzero(needs):
            each = 1  # key in every frame, or more for a wheel that turns fast
            if turns:
                fastest = np.abs(np.diff(said[n])).max() * 10 / ((times[n + 1] - times[n]) * rate)
                each = min(16, angles_per_frame(fastest))
            first, last = times[n] * rate * each, times[n + 1] * rate * each
            extra.append(np.arange(math.floor(first + 0.01) + 1, math.ceil(last - 0.01))
                         / each / rate)
        moments = np.unique(np.concatenate([times, *extra]))
        room -= len(moments)
        if room < 0:
            break
        fuller[number] = moments, fbx_curve(lists, second, moments)
    if fuller:
        fbx_write(root, target, curves, {number: {
            "KeyTime": np.round(moments * second).astype("<i8"), "KeyValueFloat": values.astype(
                "<f4"), "KeyAttrFlags": np.array([0x2104], "<i4"), "KeyAttrDataFloat": np.zeros(
                4, "<f4"), "KeyAttrRefCount": np.array([len(moments)], "<i4")}
            for number, (moments, values) in fuller.items()})


def fbx_write(root, target, curves, lists):
    """Give curves in an FBX file other lists of keys: {number: {"KeyTime": [...], ...}}."""
    if curves[next(iter(lists))].edges is None:  # the text form
        with open(target, "rb") as f:
            data = f.read()
        with open(target, "wb") as f:
            place = 0
            for number in sorted(lists, key=lambda number: curves[number].span):
                start, stop = curves[number].span
                f.write(data[place:start] + b"\t\tDefault: 0\n\t\tKeyVer: 4009\n")
                for name, numbers in lists[number].items():
                    f.write(b"\t\t%s: *%d {\n\t\t\ta: %s\n\t\t}\n" % (
                        name.encode(), len(numbers), ",".join(
                            repr(value) for value in numbers.tolist()).encode()))
                place = stop
            f.write(data[place:])
        return
    form = "<QQQB" if root.values[0] >= 7500 else "<IIIB"
    head = struct.calcsize(form)

    def entry(place, name, count, values, inside=()):
        start = place + head + len(name) + len(values)
        within = b""
        for one in inside:
            within += entry(start + len(within), *one)
        within += b"\0" * head if inside else b""
        return struct.pack(form, start + len(within), count, len(values), len(name)) + (
            name + values + within)

    # The new curves come after all other objects. The old ones stay where they are, under a number
    # that nothing asks for, so that only what follows has to move up.
    objects = root.get("Objects")
    taken = {node.values[0] for node in objects.inside if node.values}
    spare = (number for number in itertools.count(1) if number not in taken)
    start = objects.edges[1] - head
    with open(target, "r+b") as f:
        f.seek(start)
        rest = bytearray(f.read())
        if any(rest[:head]):
            return
        for number in lists:
            node = curves[number]
            f.seek(node.edges[0] + head + len(node.name) + 1)
            f.write(struct.pack("<q", next(spare)))
        f.seek(start)
        place = start
        for number, held in lists.items():
            parts = [(b"Default", 1, b"D" + bytes(8)),
                     (b"KeyVer", 1, b"I" + struct.pack("<i", 4009))]
            parts += [(name.encode(), 1, {"i8": b"l", "f4": b"f", "i4": b"i"}[
                numbers.dtype.str[1:]] + struct.pack("<III", len(numbers), 0, numbers.nbytes)
                + numbers.tobytes()) for name, numbers in held.items()]
            place += f.write(entry(place, b"AnimationCurve", 3, b"L" + struct.pack("<q", number)
                                   + b"S" + struct.pack("<I", 11) + b"\0\x01AnimCurve"
                                   + b"S" + bytes(4), parts))
        grown = place - start

        def move(place, stop):
            while place + head <= stop:
                end, _, long, length = struct.unpack_from(form, rest, place - start)
                if not end:
                    break
                struct.pack_into(form[:2], rest, place - start, end + grown)
                if place + head + length + long < end:
                    move(place + head + length + long, end)
                place = end

        move(objects.edges[1], start + len(rest))
        f.write(rest)
        f.seek(objects.edges[0])
        f.write(struct.pack(form[:2], objects.edges[1] + grown))


FBX_RATES = {1: 120, 2: 100, 3: 60, 4: 50, 5: 48, 6: 30, 7: 30, 8: 30 / 1.001, 9: 30 / 1.001,
             10: 25, 11: 24, 12: 1000, 13: 24 / 1.001, 15: 96, 16: 72, 17: 60 / 1.001,
             18: 120 / 1.001}


def fbx_rate(root):
    settings = root.get("GlobalSettings")
    found = settings.properties() if settings else {}
    mode = (found.get("TimeMode") or [0])[0]
    if mode == 14 and found.get("CustomFrameRate"):
        return float(found["CustomFrameRate"][0])
    return FBX_RATES.get(mode)


def fbx_second(root):
    """Steps of the clock in one second. Files of the newest form count in larger steps."""
    form = root.value("FBXHeaderExtension", "OtherFlags", "TCDefinition")
    return 46186158000 if form in (None, 127) else 141120000


def fbx_takes(root):
    """The movements in the file: {name: (first second, last second) or None}. The one that the
    program was showing comes first, and the others in the order of the file."""
    second, takes = fbx_second(root), root.get("Takes")
    found = {}
    for stack in (root.get("Objects") or Node("")).all("AnimationStack"):
        about = stack.properties()
        stop = about.get("LocalStop") or about.get("ReferenceStop")
        start = about.get("LocalStart") or about.get("ReferenceStart") or [0]
        found[fbx_name(stack)] = (start[0] / second, stop[0] / second) if stop else None
    for take in takes.all("Take") if takes else ():
        times = take.get("LocalTime")
        if times and len(times.values) > 1 and take.values:
            found[str(take.values[0])] = times.values[0] / second, times.values[1] / second
    current = takes and takes.value("Current")
    return dict(sorted(found.items(), key=lambda item: item[0] != current))


def fbx_movement(takes, report):
    """Blender plays the first movement of each thing. When every movement has things of its own,
    like the pairs of some programs ("Rig|RigAction"), they belong together. Two that move the same
    thing are a choice: then the one that was asked for counts, or else the first. Returns the
    names of the movements that are played."""
    order = {name: number for number, name in enumerate(takes)}
    actions = sorted(bpy.data.actions, key=lambda action: (
        order.get(action.name, len(order)), action.name))

    def lives(action, slot):
        for layer in action.layers:
            for strip in layer.strips:
                bag = strip.channelbag(slot)
                for curve in bag.fcurves if bag else ():
                    values = np.empty(len(curve.keyframe_points) * 2, np.float32)
                    curve.keyframe_points.foreach_get("co", values)
                    if len(values) > 2 and np.ptp(values[1::2]) > 1e-5:
                        return True
        return False

    holders, moved = [], {}
    for blocks in (bpy.data.objects, bpy.data.cameras, bpy.data.shape_keys, bpy.data.materials):
        for block in blocks:
            for holder in (block, getattr(block, "node_tree", None)):
                data = holder.animation_data if holder else None
                if not data or not data.action or not data.action_slot:
                    continue
                name = data.action_slot.identifier
                pairs = [(action, slot) for action in actions for slot in action.slots
                         if slot.identifier == name]
                pairs.sort(key=lambda pair: "|" in pair[0].name and not (  # "Rig|RigAction"
                    pair[0].name.split("|")[1].startswith(block.name)))
                living = [pair for pair in pairs if lives(*pair)]
                holders.append((data, pairs, living))
                for action, _ in living:
                    moved.setdefault(action.name, []).append(len(holders))
    movers = [number for numbers in moved.values() for number in numbers]
    if report.wanted:
        playing = {action.name for action in actions if same_name(report.wanted, action.name)}
        if not playing:
            raise no_animation(report.wanted, takes)
    elif any("|" in name for name in moved) or len(movers) == len(set(movers)):
        playing = {living[0][0].name for _, _, living in holders if living}
    else:
        playing = {min(moved, key=lambda name: order.get(name, len(order)))}
    choices = []
    for data, pairs, living in holders:
        named = [action.name for action, _ in living]
        choices = named if len(named) > len(choices) else choices
        there = [pair for pair in living + pairs if pair[0].name in playing]
        if there:
            data.action, data.action_slot = there[0]
        elif living:  # it stands still in this one
            data.action = None
    if len(choices) > 1:
        this = next((name for name in choices if name in playing), choices[0])
        report.say("notes", "the file has %d animations (%s); this one is %s" % (
            len(choices), names(choices, 8), short(this)))
    return [name for name in takes if name in playing]


def same_name(wanted, name):
    """Whether someone means this animation: "Walk" is also the one that is called "Rig|Walk"."""
    return wanted.lower() in (name.lower(), name.split("|")[-1].lower())


def no_animation(wanted, there):
    there = [name for name in there if name]
    return Refuse("there is no animation called %s; the file has %s" % (
        short(wanted), names(there, 8) if there else "no names for its animation"),
        "no_animation")


def import_fbx(path, folder, work, report, scene):
    copy, facts = prepare_fbx(path, folder, work, report)
    root = facts["root"]
    settings = (root.get("GlobalSettings") or Node("")).properties()
    axis = (settings.get("UpAxis") or [1])[0]
    report.facts["up"] = {0: "X", 1: "Y", 2: "Z"}.get(axis, "Y")
    report.facts["meters_per_unit"] = round((settings.get("UnitScaleFactor") or [1])[0] / 100, 8)
    rate = fbx_rate(root)
    if rate:
        set_rate(scene, rate)
    call(bpy.ops.wm.fbx_import, filepath=copy, anim_offset=0.0, use_custom_props=False,
         import_subdivision=True, ignore_leaf_bones=True)
    if rate:
        set_rate(scene, rate)
    for image in bpy.data.images:  # give the pictures their own names back
        token = re.search(r"qr\d{4}", image.filepath)
        known = facts["pictures"].get(token[0]) if token else None
        if not known:
            continue
        image.name = known["name"]
        if known["inside"]:
            continue
        report.file("image", known["path"] or known["name"], bool(known["path"]))
        if known["path"]:
            image.source = "FILE"
            image.filepath = known["path"]
        else:
            image["missing"] = True
    for name, held in fbx_owned(root, "Camera").items():
        size = [(held[0][1].get("Aspect" + side) or [0])[0] for side in ("Width", "Height")]
        if min(size) >= 100 and size != [320, 200]:  # programs write a form here, or a real size
            report.sizes[name] = size if min(size) >= 700 else (size[0] / size[1], 1.0)
        view, mode = ((held[0][1].get(setting) or [0])[0] for setting in (
            "FieldOfView", "ApertureMode"))
        data = getattr(bpy.data.objects.get(name), "data", None)
        if isinstance(data, bpy.types.Camera) and mode in (1, 2) and 0 < view < 179 and not any(
                curve.data_path == "lens" for curve in curves_of(data)):  # the view says it, and
            film = data.sensor_width if mode == 1 else data.sensor_height  # not the lens
            data.lens = film / 2 / math.tan(math.radians(view) / 2)
    fbx_skins(scene)
    fbx_levels(root)
    fbx_hidden(root, report.facts["program"])
    fbx_colors(root, report.facts["program"])
    fbx_lights(root)
    curved = [fbx_name(node) for node in (root.get("Objects") or Node("")).all("Geometry")
              if len(node.values) > 2 and re.search(r"nurbs?surface|nurbs?$|patch|boundary",
                                                    str(node.values[2]), re.IGNORECASE)]
    if curved:
        report.say("lost", "%s of the kind NURBS (%s)" % (count(len(curved), "shape"),
                                                          names(curved)))
    movers, textures = ({node.values[0] for node in (root.get("Objects") or Node("")).all(kind)
                         if node.values} for kind in ("AnimationCurveNode", "Texture"))
    if any(child in movers and parent in textures for child, parent, _ in fbx_links(root)):
        report.say("lost", "the sliding of a texture, which lies still in its first place")
    cached = fbx_caches(root)
    if cached:
        report.say("lost", "the animation of %s, which stands in a cache file beside the FBX file"
                   % names(cached))
    takes = fbx_takes(root)
    played = fbx_movement(takes, report)
    times = [takes[name] for name in played or list(takes)[:1]
             if takes[name] and takes[name][1] > takes[name][0]]
    if not times or not rate:
        fbx_targets(root, scene, [scene.frame_current])
        return None
    span = tuple(round(pick(time[n] for time in times) * rate) for n, pick in ((0, min), (1, max)))
    if span[1] - span[0] >= MAX_FRAMES:
        return span  # film_span() says that it is too long
    frames, seen = range(span[0], span[1] + 1), {}
    fbx_targets(root, scene, frames)
    try:
        curves = fbx_curves(root, path, rate, frames, played, bool(report.wanted))
    except (ValueError, zlib.error, struct.error):
        curves = {}
    fades = {}
    for (kind, name, setting), values in curves.items():
        if kind == "Material":
            fades.setdefault(name, {})[setting] = values
            continue
        owner = bpy.data.objects.get(name)
        if owner is None:
            continue
        if setting == "Visibility":
            for part in (owner, *owner.children_recursive):
                there = [value > 0.5 for value in values[:, 0]]
                seen[part] = [a and b for a, b in zip(seen[part], there)] if part in seen else there
        elif owner.type == "LIGHT" and setting == "Color":
            animate(owner.data, "color", frames, values)
        elif owner.type == "LIGHT" and setting == "Intensity":
            owner.data["qr_change"] = [float(value) / 100 for value in values[:, 0]]
            owner.data["qr_frames"] = [frames[0], frames[-1]]
        elif owner.type == "LIGHT" and owner.data.type == "SPOT" and setting == "OuterAngle":
            animate(owner.data, "spot_size", frames, np.radians(np.clip(values[:, 0], 1, 180)))
        elif owner.type == "CAMERA" and owner.data.type == "PERSP" and not any(
                curve.data_path == "lens" for curve in curves_of(owner.data)):
            said = [held.get(setting) for _, held in fbx_owned(root, "Camera").get(name, ())]
            if said and said[0] and 0 < said[0][0] < 179:  # the view that the lens stands for
                views = np.tan(np.radians(np.clip([said[0][0], *values[:, 0]], 0.1, 178)) / 2)
                animate(owner.data, "lens", frames, owner.data.lens * views[0] / views[1:])
    come_and_go(seen, frames)
    fbx_fades(root, fades, frames, report.facts["program"])
    return span


def fbx_fades(root, fades, frames, program):
    """Materials whose color, glow or glass changes during the film."""
    said = {fbx_name(node): node.properties() for node in (
        root.get("Objects") or Node("")).all("Material")}
    for name, changes in fades.items():
        material = bpy.data.materials.get(name)
        shader = shader_of(material) if material else None

        def now(setting, otherwise):
            """A setting on every frame."""
            fixed = [part for part in said.get(name, {}).get(setting) or ()
                     if isinstance(part, (int, float))] or otherwise
            return changes.get(setting, np.tile(np.array(fixed, float), (len(frames), 1)))

        def put(socket, values):
            entry = shader.inputs[socket] if shader else None
            image = getattr(entry.links[0].from_node, "image", None) if entry and (
                entry.is_linked) else None
            if entry and (not entry.is_linked or image and image.get("missing")):
                animate(material.node_tree, None, frames, values, entry=entry)

        def color(kind):
            values = now(kind + "Color", [0.8] * 3) * now(kind + "Factor", [1.0])
            if program == "Cinema 4D":
                values = np.array([linear(value) for value in values])
            return np.column_stack([values[:, :3], np.ones(len(frames))])

        if {"DiffuseColor", "DiffuseFactor"} & changes.keys():
            put("Base Color", color("Diffuse"))
        if {"EmissiveColor", "EmissiveFactor"} & changes.keys() and shader:
            put("Emission Color", color("Emissive"))
            shader.inputs["Emission Strength"].default_value = 1.0
        if "Opacity" in changes:
            put("Alpha", np.clip(changes["Opacity"][:, 0], 0, 1))
        elif {"TransparentColor", "TransparencyFactor"} & changes.keys():
            put("Alpha", np.clip(1 - now("TransparentColor", [1.0] * 3).mean(axis=1) * now(
                "TransparencyFactor", [1.0])[:, 0], 0, 1))


def linear(color):
    """The amount of light behind a color as a screen shows it."""
    return [part / 12.92 if part <= 0.04045 else ((part + 0.055) / 1.055) ** 2.4
            for part in color[:3]]


def as_light(material):
    """Cinema 4D writes a color as the screen shows it, where others write the amount of light."""
    shader = shader_of(material)
    for name in ("Base Color", "Emission Color") if shader else ():
        socket = shader.inputs[name]
        if not socket.is_linked:
            socket.default_value = (*linear(socket.default_value), 1)


def fbx_colors(root, program):
    """The color of a metal has a place of its own in FBX. Without it a metal is black. And the
    older materials say how narrow a highlight is: give it the same width in Blender."""
    said = {}
    for node in (root.get("Objects") or Node("")).all("Material"):
        said.setdefault(fbx_name(node), node.properties())
    for material in bpy.data.materials:
        shader = shader_of(material)
        found = said.get(material.name) or said.get(re.sub(r"\.\d{3}$", "", material.name))
        if not shader or not found:
            continue
        color = shader.inputs["Base Color"]
        if not color.is_linked and max(color.default_value[:3]) < 0.004:
            for name in ("ReflectionColor", "SpecularColor", "Specular"):
                shine = [part for part in found.get(name) or () if isinstance(part, float)]
                if len(shine) == 3 and max(shine) > 0.02:
                    color.default_value = (*shine, 1)
                    shader.inputs["Metallic"].default_value = 1.0
                    break
        narrow = [part for part in found.get("ShininessExponent") or found.get("Shininess") or ()
                  if isinstance(part, (int, float)) and part >= 0]
        gloss = shader.inputs["Roughness"]
        if narrow and not any("|" in str(name) for name in found) and not gloss.is_linked and (
                abs(gloss.default_value - max(0, 1 - math.sqrt(narrow[0]) / 10)) < 0.02):
            gloss.default_value = (2 / (narrow[0] + 2)) ** 0.25  # Blender makes a mirror of 100
        if program == "Cinema 4D":
            as_light(material)


def fbx_owned(root, kind):
    """(settings of the object, settings of what it holds) for each camera or light, by name."""
    objects = root.get("Objects") or Node("")
    held = {node.values[0]: node for node in objects.all("NodeAttribute")
            if len(node.values) > 2 and node.values[2] == kind}
    models = {node.values[0]: node for node in objects.all("Model") if node.values}
    found = {}
    for child, parent, _ in fbx_links(root):
        if child in held and parent in models:
            model = models[parent]
            found.setdefault(fbx_name(model), []).append(
                (model.properties(), held[child].properties()))
    for model in models.values():  # the older form has everything in the model
        if len(model.values) > 1 and model.values[-1] == kind and kind != "Null":
            if fbx_name(model) not in found:
                found.setdefault(fbx_name(model), []).append((model.properties(),
                                                              model.properties()))
    return found


def fbx_skins(scene):
    """A skin can also hang on the top of its skeleton, as with Biped in 3ds Max. For Blender that
    is not a bone but the skeleton itself, and it leaves out that part of the skin. So give it a
    bone of its own, which stands still in the skeleton."""
    missing = set()
    for owner in things(scene, "MESH"):
        for modifier in owner.modifiers:
            skeleton = modifier.object if modifier.type == "ARMATURE" else None
            name = re.sub(r"\.\d{3}$", "", skeleton.name) if skeleton else ""
            if name and name in owner.vertex_groups and name not in skeleton.data.bones:
                missing.add((skeleton, name))
    for skeleton, name in sorted(missing, key=lambda pair: pair[0].name):
        bpy.context.view_layer.objects.active = skeleton
        bpy.ops.object.mode_set(mode="EDIT")
        skeleton.data.edit_bones.new(name).tail = 0, 0, 1
        bpy.ops.object.mode_set(mode="OBJECT")


def fbx_levels(root):
    """A shape can be in the file a few times, for near and for far. Keep the one for near."""
    objects = root.get("Objects") or Node("")
    groups = {node.values[0] for node in objects.all("NodeAttribute")
              if node.values[-1:] == ["LodGroup"]}
    models = {node.values[0]: fbx_name(node) for node in objects.all("Model") if node.values}
    links = list(fbx_links(root)) if groups else []
    for owner in [parent for child, parent, _ in links if child in groups]:
        levels = [models[child] for child, parent, _ in links
                  if parent == owner and child in models]
        levels.sort(key=lambda name: int((re.search(r"LOD_?(\d+)", name, re.I) or [0, 0])[1]))
        for name in levels[1:]:
            far = bpy.data.objects.get(name)
            if far is not None:
                bpy.data.batch_remove([far, *(o for o in far.children_recursive)])


def fbx_links(root):
    """What hangs on what: (child, parent, setting of the parent)."""
    for link in (root.get("Connections") or Node("")).inside:
        if len(link.values) > 2:
            yield link.values[1], link.values[2], link.values[3] if len(link.values) > 3 else ""


def fbx_targets(root, scene, frames):
    """A camera or a lamp with a target looks at it. Not every program also writes how it is turned
    then, so turn those to their target on every frame."""
    names = {node.values[0]: fbx_name(node) for node in
             (root.get("Objects") or Node("")).all("Model") if node.values}
    pairs = [(scene.objects.get(names.get(parent, "")), scene.objects.get(names.get(child, "")))
             for child, parent, setting in fbx_links(root) if setting == "LookAtProperty"]
    pairs = [(owner, target) for owner, target in pairs if owner and target
             and owner.type in ("CAMERA", "LIGHT")]

    def chain(owner):
        while owner is not None:
            yield owner
            owner = owner.parent

    still = not any(moves(part) for pair in pairs for owner in pair for part in chain(owner))
    turns, wrong = {owner: [] for owner, _ in pairs}, set()
    frames = [frames[0]] if still else frames
    for frame in frames if pairs else ():
        scene.frame_set(frame)
        for owner, target in pairs:
            way = target.matrix_world.translation - owner.matrix_world.translation
            now = owner.matrix_world.to_3x3() @ Vector((0, 0, -1))
            if way.length > 1e-6 and now.length > 1e-9 and now.angle(way) > 0.01:
                wrong.add(owner)
            above = owner.matrix_world @ owner.matrix_basis.inverted()
            turns[owner].append(above.to_3x3().normalized().inverted().to_quaternion()
                                @ way.to_track_quat("-Z", "Y"))
    for owner in wrong:
        for curve in [c for c in curves_of(owner) if c.data_path.startswith("rotation")]:
            for layer in owner.animation_data.action.layers:
                for strip in layer.strips:
                    strip.channelbag(owner.animation_data.action_slot).fcurves.remove(curve)
        owner.rotation_mode = "QUATERNION"
        animate(owner, "rotation_quaternion", frames, near_turns(turns[owner]))


def fbx_caches(root):
    """The names of shapes whose movement stands in a file of its own, beside the FBX file."""
    objects = root.get("Objects") or Node("")
    caches = {node.values[0] for node in objects.all("Deformer")
              if node.values[-1:] == ["VertexCacheDeformer"]}
    links = list(fbx_links(root)) if caches else []
    shapes = {parent for child, parent, _ in links if child in caches}
    models = {node.values[0]: fbx_name(node) for node in objects.all("Model") if node.values}
    return [models[parent] for child, parent, _ in links if child in shapes and parent in models]


def near_turns(turns):
    """The same turn has two forms: let each one stay near the last."""
    found = []
    for turn in turns:
        found.append(-turn if found and turn.dot(found[-1]) < 0 else turn)
    return found


def fbx_hidden(root, program):
    """Take out what its maker had hidden, with everything that hangs on it. A thing that comes and
    goes stays, and so do bones and cameras: hiding those changes nothing in a picture. In 3ds Max a
    hidden lamp still gives light."""
    models = {node.values[0]: node for node in (root.get("Objects") or Node("")).all("Model")
              if node.values}
    links = list(fbx_links(root))
    above = {child: parent for child, parent, _ in links if child in models and parent in models}
    moving = {parent for _, parent, setting in links if setting == "Visibility"}
    about = {number: node.properties() for number, node in models.items()}

    def value(number, name):
        said = about[number].get(name)
        return float(said[0]) if said and isinstance(said[0], (int, float)) else 1.0

    def hidden(number):
        for _ in range(len(models)):
            if number in moving:
                return False
            if value(number, "Visibility") <= 0 or value(number, "Show") <= 0:
                return True
            if number not in above or value(number, "Visibility Inheritance") <= 0:
                return False
            number = above[number]
        return False

    gone = set()
    for number, node in models.items():
        owner = bpy.data.objects.get(fbx_name(node))
        if owner and owner.type in SHAPES + (() if program == "3ds Max" else ("LIGHT",)) and (
                hidden(number)):
            owner.hide_render = owner.hide_viewport = True
            gone.add(owner)  # but not when something that stays hangs on it
    bpy.data.batch_remove([owner for owner in gone if gone.issuperset(owner.children_recursive)])


def fbx_curves(root, path, rate, frames, played, only):
    """Lamps and materials that change, and things that come and go: {(kind, name, setting): values
    per frame}. Blender reads how things move, and leaves this out. They come from the movements
    that are played and, unless ONLY those count, from one with the name of the thing itself."""
    objects = root.get("Objects") or Node("")
    owners = {node.values[0]: node for node in objects.all("Model") + objects.all("NodeAttribute")
              + objects.all("Material") if node.values}
    wanted = {"Camera": ("Visibility", "FieldOfView"), "Light": (
        "Visibility", "Intensity", "Color", "OuterAngle"), "Material": (
        "DiffuseColor", "DiffuseFactor", "EmissiveColor", "EmissiveFactor", "TransparentColor",
        "TransparencyFactor", "Opacity")}
    curves = {node.values[0]: node for node in objects.all("AnimationCurve") if node.values}
    groups = {node.values[0] for node in objects.all("AnimationCurveNode") if node.values}
    links = list(fbx_links(root))
    holder = {child: parent for child, parent, _ in links
              if child in owners and parent in owners and owners[child].name == "NodeAttribute"}
    parts, second = {}, fbx_second(root)
    for child, parent, what in links:
        if child in curves and parent in groups:
            parts.setdefault(parent, {})[str(what).split("|")[-1]] = curves[child]
    stacks = {node.values[0]: fbx_name(node) for node in objects.all("AnimationStack")
              if node.values}
    layers = {child: stacks[parent] for child, parent, _ in links if parent in stacks}
    movement = {child: layers[parent] for child, parent, _ in links if parent in layers}
    found = {}
    at = np.array(frames) / rate
    for child, parent, what in links:
        if child not in parts or parent not in owners:
            continue
        owner = owners[parent]
        kind = "Material" if owner.name == "Material" else str(owner.values[-1])
        if what not in wanted.get(kind, ("Visibility",)):
            continue
        name = fbx_name(owners.get(holder.get(parent), owner))
        where = movement.get(child)
        if where and played and where not in played and (only or not where.startswith(name + "|")):
            continue
        columns = []
        for part in ("X", "Y", "Z") if what.endswith("Color") else (what,):
            curve = parts[child].get(part)
            lists = fbx_lists(path, curve) if curve is not None and curve.span else {}
            values = fbx_curve(lists, second, at, held=what == "Visibility")  # there or not
            if values is not None:
                columns.append(values)
            else:
                said = owner.properties().get(what) or [0, 0, 0]
                columns.append(np.full(len(at), float(said[min(len(columns), len(said) - 1)])))
        if any(np.ptp(column) > 1e-6 for column in columns):
            found.setdefault((kind, name, what), np.column_stack(columns))
    return found


def come_and_go(seen, frames):
    """Hide and show objects: {object: [whether it is there, for each frame]}."""
    for owner, there in seen.items():
        hidden = [not here for here in there]
        animate(owner, "hide_render", frames, hidden, held=True)
        animate(owner, "hide_viewport", frames, hidden, held=True)


def fbx_lights(root):
    """FBX has no units for light: 100 is a normal lamp that lights near and far alike. Blender
    counts in watts, and its lamps grow weaker with distance."""
    lamps = fbx_owned(root, "Light")
    for owner in sorted((o for o in bpy.data.objects if o.type == "LIGHT"), key=lambda o: o.name):
        name = owner.name if owner.name in lamps else re.sub(r"\.\d{3}$", "", owner.name)
        if not lamps.get(name):
            continue
        about = lamps[name].pop(0) if len(lamps[name]) > 1 else lamps[name][0]
        model, lamp = about

        def number(key, otherwise):
            value = (lamp.get(key) or [otherwise])[0]
            return float(value) if isinstance(value, (int, float)) else otherwise

        kind = int(number("LightType", 0))
        strength = number("Intensity", 100) / 100
        light = owner.data
        light.exposure = 0 if hasattr(light, "exposure") else None
        if kind == 1 or light.type == "SUN":
            light.type = "SUN"
            light = bpy.data.lights[light.name]
            light["qr_sun"] = strength
            continue
        if kind == 3:
            light.type = "AREA"
            light = bpy.data.lights[light.name]
            light.shape = "DISK"
        # A lamp of 100 gives a white wall the full brightness, at any distance.
        light["qr_flat"] = strength
        light["qr_decay"] = int(number("DecayType", 0))


# The rest is shared by every kind of file ----------------------------------------------------


def set_rate(scene, rate):
    """Frames per second. Blender keeps 23.976 as 24 / 1.001."""
    whole = max(1, round(rate))
    if abs(rate - whole) < 1e-3:
        base = 1.0
    elif abs(round(rate * 1.001) / 1.001 - rate) < 5e-3:
        whole, base = round(rate * 1.001), 1.001
    else:
        whole = math.ceil(rate)
        base = whole / rate
    scene.render.fps, scene.render.fps_base = whole, base


def rate_of(scene):
    return scene.render.fps / scene.render.fps_base


def things(scene, *kinds):
    """The objects of the scene by name. An importer adds them in another order every time."""
    return sorted((owner for owner in scene.objects if not kinds or owner.type in kinds),
                  key=lambda owner: owner.name)


def call(operator, **options):
    """Run an importer with the options that this Blender knows."""
    known = operator.get_rna_type().properties.keys()
    try:
        done = operator(**{key: value for key, value in options.items() if key in known})
    except RuntimeError as error:
        lines = [re.sub(r"^(Error|Warning):\s*", "", line.strip()) for line in
                 str(error).splitlines()]
        lines = [line for line in lines if line and not line.startswith(("Location:", "File ",
                                                                         "Traceback", "Python:"))]
        raise Refuse("the file is damaged, so save it again" + (
            " (%s)" % short(lines[-1], 120) if lines else ""))
    if "FINISHED" not in done:
        raise Refuse("the file is damaged or empty, so save it again")


def curves_of(block):
    """The curves that move a data-block."""
    data = block.animation_data
    if not data or not data.action or not data.action_slot:
        return
    for layer in data.action.layers:
        for strip in layer.strips:
            bag = strip.channelbag(data.action_slot)
            yield from bag.fcurves if bag else ()


def new_curve(block, path, index):
    anim = block.animation_data or block.animation_data_create()
    if anim.action is None:
        anim.action = bpy.data.actions.new(block.name)
    return anim.action.fcurve_ensure_for_datablock(block, path, index=index)


def animate(block, path, frames, values, held=False, entry=None):
    """Give a property a value on every frame. Only a number that changes gets keyframes. ENTRY is
    the socket of a node in BLOCK, and stands for the path to it."""
    values = np.asarray(values, dtype=np.float64)
    rows = values.reshape(len(values), -1)
    owner, name = (entry, "default_value") if entry else (block, path)
    path = entry.path_from_id("default_value") if entry else path
    kind = type(getattr(owner, name))
    setattr(owner, name, kind(values[0]) if values.ndim == 1 else [float(v) for v in rows[0]])
    moves = False
    for index in range(rows.shape[1]):
        column = rows[:, index]
        if np.ptp(column) <= 1e-7 * max(1.0, np.abs(column).max()):
            continue
        moves = True
        keep = np.ones(len(column), bool)  # a key in a straight line changes nothing
        if held:
            keep[1:] = column[1:] != column[:-1]
        elif len(column) > 2:
            flat = np.abs(column[1:-1] * 2 - column[:-2] - column[2:]) <= 1e-7 * max(
                1.0, np.abs(column).max())
            keep[1:-1] = ~flat
        curve = new_curve(block, path, index)
        points = curve.keyframe_points
        points.clear()
        points.add(int(keep.sum()))
        points.foreach_set("co", np.column_stack(
            [np.asarray(frames, float)[keep], column[keep]]).ravel())
        points.foreach_set("interpolation", [0 if held else 1] * len(points))
        curve.update()
    return moves


# USD ---------------------------------------------------------------------------------------


def usd_layers_of(path):
    """The files that a USD file is built from, one step deep."""
    from pxr import Sdf, Tf
    try:
        layer = Sdf.Layer.FindOrOpen(path)
    except Tf.ErrorException:
        return []
    return [os.path.realpath(layer.ComputeAbsolutePath(used))
            for used in layer.GetCompositionAssetDependencies()] if layer else []


class UsdFiles:
    """A USD file with every file it is built from. A path that leads out of the folder is changed
    in memory before anything opens it, and the files on disk stay as they are."""

    def __init__(self, path, folder, report):
        self.folder, self.report = folder, report
        self.layers, self.absent = {}, []
        self.root = self._open(path)
        if self.root is None:
            raise Refuse("the USD file is damaged, so export it again")
        absent = sorted(set(self.absent))
        if absent:
            one = len(absent) == 1
            how = ("put %s in the folder of the file" % ("it" if one else "them")
                   if folder.open else "with the whole folder in one .zip %s along" % (
                       "it comes" if one else "they come"))
            report.say("lost", "%s: %s" % (
                "%s, a part of this scene" % names(absent) if one else
                "%d parts of this scene (%s)" % (len(absent), names(absent)), how))

    def _open(self, path):
        from pxr import Sdf, Tf, UsdUtils
        if path in self.layers:
            return self.layers[path]
        try:
            layer = Sdf.Layer.FindOrOpen(path)
        except Tf.ErrorException:
            layer = None
        self.layers[path] = layer
        if layer is None:
            return None
        layer.SetPermissionToEdit(True)
        parts, uses = set(), set(layer.GetCompositionAssetDependencies())
        places = {}

        def look(place):
            """Remember where each path stands: that names the material of a picture."""
            setting = layer.GetAttributeAtPath(place) if place.IsPropertyPath() else None
            if setting and str(setting.typeName) in ("asset", "asset[]"):
                for value in [setting.default] + [layer.QueryTimeSample(place, time) for time in
                                                  layer.ListTimeSamplesForPath(place)]:
                    for one in value if hasattr(value, "__len__") else [value] if value else ():
                        places.setdefault(one.path, []).append(str(place.GetPrimPath()))

        layer.Traverse(Sdf.Path.absoluteRootPath, look)

        def lead(asset):
            target = self._lead(layer, asset, asset in uses, asset in places)
            if not target and _is_picture(asset):
                name = re.split(r"[\\/]", asset)[-1]
                for place in places.get(asset, ()):
                    self.report.places.append((name, set(place.split("/"))))
            if asset in uses and target:
                parts.add(layer.ComputeAbsolutePath(target))
            return target

        self._drop_templates(layer)
        UsdUtils.ModifyAssetPaths(layer, lead)
        for part in sorted(parts):
            if self._open(part) is None:
                self.report.say("lost", "%s is damaged, so its part of the scene is missing"
                                % os.path.basename(part))
                layer.UpdateCompositionAssetDependency(part, "")
        return layer

    def _lead(self, layer, asset, is_layer, is_setting):
        """Where a path in a layer may lead: inside the folder, or nowhere."""
        from pxr import Ar
        name = re.split(r"[\\/]", asset.strip("`\"'").split(":SDF_FORMAT_ARGS:")[0])[-1]
        if name.lower().endswith(".mdl"):
            return name  # a shader, which nothing here opens
        if asset.startswith("`"):
            full = ""
        else:
            full = layer.ComputeAbsolutePath(asset.split(":SDF_FORMAT_ARGS:")[0])
        if full and Ar.IsPackageRelativePath(full):
            package = Ar.SplitPackageRelativePathOuter(full)[0]
            if self.folder.holds(package) and Ar.GetResolver().Resolve(full):
                return asset
        base = os.path.dirname(Ar.SplitPackageRelativePathOuter(layer.realPath)[0]
                               if Ar.IsPackageRelativePath(layer.realPath) else layer.realPath)
        kind = "layer" if is_layer else "image" if _is_picture(name) else "file"
        found = self._tiles(asset, base) if "<UDIM>" in asset or "<UVTILE>" in asset else (
            full if full and os.path.isfile(full) and self.folder.holds(full) else
            self.folder.find(asset, base))
        known = os.path.splitext(name)[1].lower() in PICTURES | set(KINDS) | {".vdb", ".mtlx"}
        if is_layer or is_setting and known:  # a name inside Unreal, or a note, is no file
            self.report.file(kind, found or name, bool(found))
        if is_layer and not found:
            self.absent.append(name)
        return found or ""

    def _tiles(self, asset, base):
        """The path of a picture in tiles, when at least one of them is here."""
        parts = re.split(r"<UDIM>|<UVTILE>", re.split(r"[\\/]", asset)[-1])
        pattern = re.compile(r"(?:\d{4}|u\d+_v\d+)".join(map(re.escape, parts)), re.IGNORECASE)
        there = os.path.dirname(os.path.join(base, asset.replace("\\", "/")))
        for paths in ([there] if self.folder.holds(there) and os.path.isdir(there) else []), None:
            files = ([os.path.join(folder, name) for folder in paths
                      for name in sorted(os.listdir(folder))] if paths is not None else
                     self.folder.every_file())
            for path in files:
                if pattern.fullmatch(os.path.basename(path)):
                    mark = "<UDIM>" if "<UDIM>" in asset else "<UVTILE>"
                    return os.path.join(os.path.dirname(path), mark.join(parts))
        return None

    def _drop_templates(self, layer):
        """Movement can sit in a row of files that a text names, which is no path for USD."""
        def look(specs):
            for spec in specs:
                if spec.HasInfo("clips"):
                    for clips in dict(spec.GetInfo("clips")).values():
                        named = str(dict(clips).get("templateAssetPath", ""))
                        there = layer.ComputeAbsolutePath(named) if named else ""
                        if there and not self.folder.holds(there):
                            spec.ClearInfo("clips")
                            break
                look(spec.nameChildren)
        look(layer.rootPrims)


def texts_in(value):
    """Every text in a dictionary, with its key."""
    if hasattr(value, "items"):
        return [text for key, inner in value.items() for text in [str(key)] + texts_in(inner)]
    return [str(value)]


def usd_program(layers):
    """The program that wrote a USD file. Each of them leaves its name in another place."""
    layers = [layer for layer in layers if layer]
    for layer in layers:
        said = [re.sub(r"\S*[\\/][^\\/\s]+[\\/]\S*", " ", text) for text in  # a path says nothing
                texts_in(layer.customLayerData) + [layer.documentation, layer.comment]]
        for text in sorted(said, key=lambda text: not re.search(r"\d", text)):
            found = program_in(text)
            if found[0]:
                return found
    for layer in layers:
        for mark in marks_in(layer):
            found = program_in(mark)
            if found[0]:
                return found[0], None
    return None, None


def marks_in(layer, most=4000):
    """The names that programs leave on the parts of a USD file: data of their own, and settings
    and schemas that only they have."""
    todo = list(layer.rootPrims)
    for spec in todo:  # it grows while it is read
        if len(todo) < most:
            todo.extend(spec.nameChildren)
        yield spec.name if spec.name == "HoudiniLayerInfo" else ""
        if spec.HasInfo("customData"):
            yield " ".join(texts_in(dict(spec.GetInfo("customData")))[:20])
        if spec.HasInfo("apiSchemas"):
            listed = spec.GetInfo("apiSchemas").GetAddedOrExplicitItems()
            yield " ".join(map(str, listed))
        for setting in spec.properties:
            if re.match(r"(info:)?(houdini|unreal|maya|c4d|omni|blender)", setting.name, re.I):
                yield setting.name.replace("info:", "").replace(":", " ")
            if setting.HasInfo("customData"):
                yield " ".join(texts_in(dict(setting.GetInfo("customData")))[:20])


def usd_rate(stage):
    """(frames per second, steps of the time in the file per second)."""
    steps = stage.GetTimeCodesPerSecond()
    if stage.HasAuthoredMetadata("framesPerSecond"):
        rate = stage.GetFramesPerSecond()
    else:
        rate = steps if 10 <= steps <= 120 else 24.0
    return (rate if 1 <= rate <= 240 else 24.0), steps


def usd_moments(stage):
    """First and last moment for which the file has a value of its own."""
    first, last = math.inf, -math.inf
    for prim in stage.TraverseAll():
        for attribute in prim.GetAuthoredAttributes():
            if attribute.GetNumTimeSamples() > 1:
                early = attribute.GetBracketingTimeSamples(-1e12)
                late = attribute.GetBracketingTimeSamples(1e12)
                first = min(first, early[0]) if early else first
                last = max(last, late[-1]) if late else last
    return (first, last) if first < last else None


class UsdMap(bpy.types.USDHook):
    """Remembers what Blender made of each part of a USD file."""
    bl_idname = "qubera_usd_map"
    bl_label = "Map of the USD file"
    made = {}

    @staticmethod
    def on_import(context):
        UsdMap.made = {str(path): list(blocks) for path, blocks in context.get_prim_map().items()}
        return True


def import_usd(path, folder, work, report, scene):
    from pxr import Sdf, Tf, Usd, UsdGeom, UsdShade
    files = UsdFiles(path, folder, report)
    root = files.root
    program, version = usd_program(files.layers.values())
    report.facts.update(program=program, program_version=version)
    try:
        stage = Usd.Stage.Open(root)
        rate, steps = usd_rate(stage)
        # One layer around it with the time in frames, and then everything in one file.
        cover = Sdf.Layer.CreateAnonymous(".usda")
        cover.subLayerPaths.append(root.identifier)
        cover.timeCodesPerSecond = cover.framesPerSecond = rate
        for key in ("upAxis", "metersPerUnit", "defaultPrim"):
            if root.pseudoRoot.HasInfo(key):
                cover.pseudoRoot.SetInfo(key, root.pseudoRoot.GetInfo(key))
        flat = Usd.Stage.Open(cover).Flatten(False)
        flat.timeCodesPerSecond = flat.framesPerSecond = rate
        usd_color_spaces(flat, report)
        stage = Usd.Stage.Open(flat)
    except Tf.ErrorException:
        raise Refuse("the USD file is damaged, so export it again")
    if not any(prim.IsA(UsdGeom.Gprim) or prim.IsA(UsdGeom.PointInstancer)
               for prim in Usd.PrimRange.Stage(stage, Usd.TraverseInstanceProxies())):
        raise Refuse(NO_SHAPE, "no_shapes")
    report.facts["up"] = str(UsdGeom.GetStageUpAxis(stage))
    report.facts["meters_per_unit"] = round(UsdGeom.GetStageMetersPerUnit(stage), 8)
    set_rate(scene, rate)
    span = None
    if root.HasStartTimeCode() and root.HasEndTimeCode() and root.endTimeCode > root.startTimeCode:
        span = root.startTimeCode * rate / steps, root.endTimeCode * rate / steps
    span = span or usd_moments(stage)
    if span:
        flat.startTimeCode, flat.endTimeCode = span
        span = math.floor(span[0] + 1e-6), math.ceil(span[1] - 1e-6)
    frames = range(span[0], span[1] + 1) if span else range(1)
    usd_ties(stage)
    usd_still(stage)
    usd_loose(stage, frames)
    usd_skeletons(stage)
    usd_skins(stage)
    usd_turns(stage)
    unseen = usd_visibility(stage, frames)
    usd_colors(stage)
    usd_subdivision(stage)
    moving, looks, shifts = usd_fades(stage, frames, report)
    more, woven = usd_materials(stage, report)
    colored = any("geompropvalue" in str(UsdShade.Shader(prim).GetIdAttr().Get())
                  for prim in Usd.PrimRange.Stage(stage, Usd.TraverseInstanceProxies())
                  if prim.IsA(UsdShade.Shader)) if woven else False
    purposes = {UsdGeom.Imageable(prim).ComputePurpose() for prim in
                Usd.PrimRange.Stage(stage, Usd.TraverseInstanceProxies())
                if prim.IsA(UsdGeom.Gprim)}
    domes = [prim for prim in stage.Traverse() if prim.GetTypeName() in ("DomeLight", "DomeLight_1")
             and UsdGeom.Imageable(prim).ComputeVisibility() != "invisible"]
    if domes:  # Blender only gives the light of the sky to a world that is there
        scene.world = bpy.data.worlds.new("World")
    turning = usd_sky(stage, domes, frames)
    for dome in domes:
        name = report.picture_at(dome.GetName(), only=True)
        if name:
            report.say("lost", "the sky texture %s, with plain light in its place" % short(name))
    copy = os.path.join(work, "scene.usdc")
    flat.Export(copy)
    bpy.utils.register_class(UsdMap)
    try:
        call(bpy.ops.wm.usd_import, filepath=copy, import_subdivision=True,
             property_import_mode="NONE", import_textures_mode="IMPORT_PACK",
             import_proxy=not purposes & {"default", "render"}, import_guide=False,
             import_all_materials=True, read_mesh_attributes=colored,
             mtl_purpose="MTL_FULL", validate_meshes=True, set_frame_range=False)
    finally:
        bpy.utils.unregister_class(UsdMap)
    made = UsdMap.made
    usd_film(root, stage, made, report)
    usd_flat_views(stage, made, frames)
    usd_plain_shapes(stage, made, report)
    add_more(stage, made, more, work)
    weave(stage, made, woven, report, work, frames, moving)
    fade(made, looks, shifts, frames)
    usd_lights(stage, made, frames, report)
    turn_sky(scene, stage, turning, frames)
    for place, seen in unseen.items():
        for other, blocks in made.items():
            if other == place or other.startswith(place + "/"):
                for owner in blocks:
                    if isinstance(owner, bpy.types.Object):
                        was = owner.get("qr_seen")
                        owner["qr_seen"] = [a and b for a, b in zip(was, seen)] if was else seen
    come_and_go({owner: owner["qr_seen"] for owner in bpy.data.objects if owner.get("qr_seen")},
                frames)
    for owner in bpy.data.objects:
        if "qr_seen" in owner:
            del owner["qr_seen"]
    kept = usd_clouds(stage, made, frames, work, report)
    usd_left(stage, kept, report)
    return span


def usd_film(root, stage, made, report):
    """The camera and the size of the film, when the file says what they are."""
    from pxr import UsdGeom, UsdRender
    top = root.pseudoRoot
    first = top.GetInfo("renderSettingsPrimPath") if top.HasInfo("renderSettingsPrimPath") else ""
    marked = []
    for prim in sorted((prim for prim in stage.Traverse() if prim.IsA(UsdRender.Settings)),
                       key=lambda prim: str(prim.GetPath()) != str(first)):
        size = UsdRender.Settings(prim).GetResolutionAttr()
        for place in UsdRender.Settings(prim).GetCameraRel().GetTargets():
            marked.append((place, size.Get() if size.HasAuthoredValue() else None))
    for prim in stage.Traverse():  # Cinema 4D marks the camera itself
        if prim.IsA(UsdGeom.Camera) and prim.GetAttribute("mxnActive").Get():
            marked.append((prim.GetPath(), None))
    view = root.customLayerData.get("cameraSettings")  # NVIDIA Omniverse
    if hasattr(view, "get") and view.get("boundCamera"):
        marked.append((view.get("boundCamera"), None))
    for place, size in marked:
        for block in made.get(str(place), ()):
            if isinstance(block, bpy.types.Object) and block.type == "CAMERA":
                report.filmed = block.name
                if size:
                    report.sizes[block.name] = tuple(size)
                return


FIRE = ("flame", "flames", "fire", "heat", "burn")  # what programs call the part that glows


def usd_clouds(stage, made, frames, work, report):
    """Smoke stands in files of its own, often one for each frame. Put the parts that the scene
    shows in a row of new files, one for each frame. keep_clouds() stores them in the scene."""
    from pxr import UsdGeom, UsdVol
    kept, looks = set(), []
    if importlib.util.find_spec("openvdb") is None:  # a Blender that somebody built without it
        return kept
    for prim in stage.Traverse():
        if not prim.IsA(UsdVol.Volume):
            continue
        blocks = made.get(str(prim.GetPath()), [])  # an only child can be one with its group
        owners = [owner for owner in bpy.data.objects if owner.type == "VOLUME" and (
            owner in blocks or owner.data in blocks)]
        fields = {str(name): UsdVol.FieldAsset(stage.GetPrimAtPath(place)) for name, place
                  in UsdVol.Volume(prim).GetFieldPaths().items() if stage.GetPrimAtPath(place)}
        parts = []  # for each frame: (part, file, its name in that file, which one of that name)
        for frame in frames:
            said = [(name, *(setting.Get(frame) for setting in (
                field.GetFilePathAttr(), field.GetFieldNameAttr(), field.GetFieldIndexAttr())))
                for name, field in fields.items()]
            parts.append(tuple((name, path.resolvedPath or path.path, str(title or name),
                                index or 0) for name, path, title, index in said if path))
        size = sum(os.path.getsize(path) for path in {part[1] for listed in parts
                                                      for part in listed} if os.path.isfile(path))
        step = max(1, math.ceil(size / MAX_BAKE))
        if step > 1:
            report.say("notes", "the smoke is very detailed, so it changes on every %s frame" % (
                "second" if step == 2 else "%dth" % step))
        if report.quick:  # a few moments say where the smoke is
            step = max(step, math.ceil(len(frames) / 3))
        row = Cloud(os.path.join(work, "cloud %d" % (len(looks) + 1)))
        for number in range(len(frames)):
            row.add(number, parts[number - number % step])
        if not row.kinds:
            continue
        color, thick, own = usd_smoke(prim)
        color = color or UsdGeom.Gprim(prim).GetDisplayColorAttr().Get(frames[0])
        material = smoke(row, color, thick)
        looks.append(own)
        for owner in owners:
            data = owner.data
            data.filepath, data.is_sequence = row.first, len(row.found) > 1
            data.frame_start, data.frame_duration, data.frame_offset = frames[0], len(frames), 0
            data.materials.clear()
            data.materials.append(material)
            kept.add(data)
    if looks.count(False):
        report.say("added", "the look of gray smoke%s for %s" % (
            " and fire" if any("fire" in material for material in bpy.data.materials) else "",
            count(looks.count(False), "cloud")))
    return kept


class Cloud:
    """The files of one cloud, in the order of the film."""

    def __init__(self, folder):
        self.folder, self.found = folder, {}
        self.first, self.kinds, self.most, self.wide = "", {}, {}, 0.0

    def add(self, number, key):
        there = os.path.join(self.folder, "cloud_%06d.vdb" % (number + 1))
        if key not in self.found:
            os.makedirs(self.folder, exist_ok=True)
            self.found[key] = there if self._write(key, there) else None
        elif self.found[key]:
            try:
                os.link(self.found[key], there)
            except OSError:
                shutil.copyfile(self.found[key], there)
        self.first = self.first or self.found[key] or ""

    def _write(self, key, there):
        import openvdb
        grids = []
        for name, path, title, index in key:
            grid = self._read(path, title, index)
            if grid is None or grid.valueTypeName not in ("float", "double", "half", "vec3s") or (
                    str(grid.gridClass) == "level set") or not grid.activeVoxelCount():
                continue
            if grid.valueTypeName == "vec3s" and name not in ("Cd", "color"):
                continue  # how fast it goes, which nobody sees
            grid = grid.copy()
            grid.name, grid.saveFloatAsHalf = name, True
            grids.append(grid)
            self.kinds[name] = grid.valueTypeName
            if grid.valueTypeName != "vec3s":
                self.most[name] = max(self.most.get(name, 0), float(grid.evalMinMax()[1]))
                low, high = grid.evalActiveVoxelBoundingBox()
                self.wide = max(self.wide, max((b - a + 1) * step for a, b, step in zip(
                    low, high, grid.transform.voxelSize())))
        if grids:
            openvdb.write(there, grids=grids)
        return bool(grids)

    def _read(self, path, title, index):
        """One grid from a file, where several can have the same name."""
        import openvdb
        from pxr import Ar
        if Ar.IsPackageRelativePath(path):
            inside = Ar.GetResolver().OpenAsset(Ar.ResolvedPath(path))
            path = os.path.join(self.folder, "packed.vdb")
            with open(path, "wb") as out:
                out.write(inside.GetBuffer() if inside else b"")
        try:
            names = [grid.name for grid in openvdb.readAllGridMetadata(path)]
            same = names.count(title)
            if same > 1:
                title = "%s[%d]" % (title, min(max(index, 0), same - 1))
            return openvdb.read(path, title if same or len(names) != 1 else names[0])
        except (OSError, RuntimeError, ValueError, KeyError, LookupError):
            return None


def usd_smoke(prim):
    """(color, density, whether the file says so) of the smoke in a cloud."""
    from pxr import Usd, UsdShade
    material = UsdShade.MaterialBindingAPI(prim).ComputeBoundMaterial()[0]
    for part in Usd.PrimRange(material.GetPrim()) if material else ():
        shader = UsdShade.Shader(part)
        said = {entry.GetBaseName().lower(): entry.Get() for entry in shader.GetInputs()} if (
            shader) else {}
        color = next((said[name] for name in ("scatter_color", "smokecolor", "albedo", "color")
                      if hasattr(said.get(name), "__len__") and len(said[name]) == 3), None)
        thick = next((said[name] for name in ("density", "densityscale", "density_scale")
                      if isinstance(said.get(name), float)), None)
        if color is not None and "volume" in str(shader.GetIdAttr().Get()).lower():
            return [tuple(color)], thick, True
    return None, None, False


def smoke(row, color, thick):
    """A material for a cloud: smoke, and a glow in the place of its fire."""
    material = bpy.data.materials.new("Smoke")
    if not material.node_tree:
        material.use_nodes = True
    nodes, links = material.node_tree.nodes, material.node_tree.links
    nodes.clear()
    look, end = nodes.new("ShaderNodeVolumePrincipled"), nodes.new("ShaderNodeOutputMaterial")
    look.location, end.location = (-300, 0), (0, 0)
    links.new(look.outputs[0], end.inputs["Volume"])
    fire = next((name for name in FIRE if name in row.most), None)
    dense = "density" if "density" in row.most else next(
        (name for name in row.most if name != fire), fire)
    look.inputs["Density Attribute"].default_value = dense
    look.inputs["Color"].default_value = (*(color[0] if color else (0.5, 0.5, 0.5)), 1)
    look.inputs["Color Attribute"].default_value = next(
        (name for name in ("Cd", "color") if row.kinds.get(name) == "vec3s"), "")
    through = row.most.get(dense, 1) * row.wide  # thin smoke would not be seen at all
    look.inputs["Density"].default_value = thick or max(1.0, 4 / max(through, 1e-6))
    if fire:
        material["fire"] = True
        part, ramp = nodes.new("ShaderNodeAttribute"), nodes.new("ShaderNodeValToRGB")
        size, power = nodes.new("ShaderNodeMath"), nodes.new("ShaderNodeMath")
        part.location, size.location = (-1000, -200), (-820, -200)
        ramp.location, power.location = (-620, -120), (-620, -380)
        part.attribute_name = fire
        size.operation = power.operation = "MULTIPLY"
        size.inputs[1].default_value = 1 / max(row.most[fire], 1e-6)
        power.inputs[1].default_value = 30 / max(row.wide, 1e-6)
        colors = ramp.color_ramp.elements
        colors[0].color, colors[1].color = (0.5, 0.03, 0.0, 1), (1.0, 0.75, 0.35, 1)
        colors.new(0.45).color = (1.0, 0.22, 0.02, 1)
        links.new(part.outputs["Fac"], size.inputs[0])
        links.new(size.outputs[0], ramp.inputs[0])
        links.new(size.outputs[0], power.inputs[0])
        links.new(ramp.outputs[0], look.inputs["Emission Color"])
        links.new(power.outputs[0], look.inputs["Emission Strength"])
    return material


def usd_left(stage, kept, report):
    """Name the shapes that Blender has no form for, and the clouds without a file."""
    from pxr import UsdGeom
    left = {}
    for prim in stage.Traverse():
        if prim.GetTypeName() in ("NurbsPatch", "TetMesh", "HermiteCurves"):
            shown = UsdGeom.Imageable(prim)
            if shown.ComputeVisibility() != "invisible" and shown.ComputePurpose() in (
                    "default", "render"):
                left.setdefault(str(prim.GetTypeName()), []).append(prim.GetName())
    for volume in [volume for volume in bpy.data.volumes if volume not in kept]:
        for owner in [owner for owner in bpy.data.objects if owner.data == volume]:
            left.setdefault("cloud", []).append(owner.name)
            bpy.data.objects.remove(owner)
        bpy.data.volumes.remove(volume)
    for kind, listed in left.items():
        report.say("lost", "%s (%s)" % (count(len(listed), "cloud") if kind == "cloud" else
                                        count(len(listed), "shape") + " of the kind " + kind,
                                        names(listed)))


def usd_flat_views(stage, made, frames):
    """How wide a camera without depth looks. USD counts it in tenths of its own units."""
    from pxr import UsdGeom
    for prim in stage.Traverse():
        if not prim.IsA(UsdGeom.Camera) or (
                UsdGeom.Camera(prim).GetProjectionAttr().Get(frames[0]) != "orthographic"):
            continue
        camera, wide = UsdGeom.Camera(prim), []
        for frame in frames:
            place = UsdGeom.Xformable(prim).ComputeLocalToWorldTransform(frame)
            wide.append(max(camera.GetHorizontalApertureAttr().Get(frame),
                            camera.GetVerticalApertureAttr().Get(frame))
                        / 10 * UsdGeom.GetStageMetersPerUnit(stage) * place.GetRow3(0).GetLength())
        for block in made.get(str(prim.GetPath()), ()):
            if isinstance(block, bpy.types.Object) and block.type == "CAMERA" and min(wide) > 0:
                animate(block.data, "ortho_scale", frames, wide)


def usd_round(prim, mesh, sides=64):
    """Blender makes a ball with ten sides of a round thing. Give it more, and smooth it."""

    def number(name, otherwise):
        found = prim.GetAttribute(name).Get() if prim.HasAttribute(name) else None
        return float(found) if isinstance(found, (int, float)) else otherwise

    kind = re.sub(r"_\d$", "", str(prim.GetTypeName()))
    radius = number("radius", 1.0 if kind != "Capsule" else 0.5)
    high = number("height", 2.0 if kind != "Capsule" else 1.0) / 2
    if kind not in ("Sphere", "Cylinder", "Cone", "Capsule") or radius <= 0 or high < 0:
        return
    bow = [(radius * math.sin(math.pi * n / 32), -radius * math.cos(math.pi * n / 32))
           for n in range(33)]
    bow[0], bow[32] = (0, -radius), (0, radius)
    outline = {  # from below to above: how wide, and at what height
        "Sphere": bow, "Capsule": [(wide, place - high) for wide, place in bow[:17]]
        + [(wide, place + high) for wide, place in bow[16:]],
        "Cylinder": [(0, -high), (radius, -high), (radius, high), (0, high)],
        "Cone": [(0, -high), (radius, -high), (0, high)]}[kind]
    axis = str(prim.GetAttribute("axis").Get() or "Z") if prim.HasAttribute("axis") else "Z"
    order = {"X": (2, 0, 1), "Y": (1, 2, 0)}.get(axis, (0, 1, 2))  # from Z to its own axis
    points, faces, below = [], [], None
    for wide, place in outline:
        ring = [len(points) + (n if wide else 0) for n in range(sides)]
        for n in range(sides if wide else 1):
            turn = 2 * math.pi * n / sides
            point = wide * math.cos(turn), wide * math.sin(turn), place
            points.append([point[k] for k in order])
        for n in range(sides if below else 0):
            m = (n + 1) % sides
            faces.append(list(dict.fromkeys((below[n], below[m], ring[m], ring[n]))))
        below = ring
    old = np.array([point.co[:] for point in mesh.vertices]).reshape(-1, 3)
    if len(old) and np.abs(np.ptp(points, axis=0) - np.ptp(old, axis=0)).max() < 0.2 * np.ptp(
            old, axis=0).max():
        mesh.clear_geometry()
        mesh.from_pydata(points, [], faces)
        mesh.shade_smooth()
        mesh.set_sharp_from_angle(angle=0.6)
        mesh.update()


def usd_still(stage):
    """A value that the file gives for one moment only is no movement: make it the plain value."""
    for prim in stage.TraverseAll():
        for attribute in prim.GetAuthoredAttributes() if not prim.IsInstanceProxy() else ():
            if attribute.GetNumTimeSamples() == 1:
                value = attribute.Get(attribute.GetTimeSamples()[0])
                if value is not None:
                    attribute.Clear()
                    attribute.Set(value)


def usd_bones(stage, root, skeleton):
    """A bone in Blender has a place and a turn at rest, and no size, mirror or lean of its own. The
    skin only follows the way from rest to now. So when a skeleton has more than that, give each
    bone a clean place at rest, let go of the bone above it, and put everything in its movement.
    Returns whether the skin then moves in exactly the same way."""
    from pxr import Usd, UsdSkel, Vt
    cache = UsdSkel.Cache()
    cache.Populate(UsdSkel.Root(root), Usd.PrimDefaultPredicate)
    query = cache.GetSkelQuery(UsdSkel.Skeleton(skeleton))
    if not query:
        return True
    bind = np.array(query.GetJointWorldBindTransforms(), float).reshape(-1, 4, 4)
    names = [str(joint) for joint in query.GetJointOrder()]
    if len(bind) != len(names) or not len(bind):
        return True
    turns = bind[:, :3, :3]
    if np.abs(turns @ turns.transpose(0, 2, 1) - np.eye(3)).max() < 1e-3 and (
            np.linalg.det(turns) > 0).all():
        return True
    if (np.abs(np.linalg.det(turns)) < 1e-30).any():
        return False
    moves = query.GetAnimQuery()
    times = (moves.GetJointTransformTimeSamples() if moves else None) or [0.0]
    now = np.array([np.array(query.ComputeJointSkelTransforms(time), float).reshape(-1, 4, 4)
                    for time in times])
    skin = np.linalg.inv(bind) @ now
    clean = np.tile(np.eye(4), (len(names), 1, 1))
    clean[:, 3, :3] = bind[:, 3, :3]
    for number in range(len(names)):  # along the lines in which the skin stretches
        left, sizes, right = np.linalg.svd(skin[len(times) // 2, number, :3, :3])
        if np.ptp(sizes) < 1e-4 * sizes.max():
            left, _, right = np.linalg.svd(turns[number])
            left = (left @ right).T
        clean[number, :3, :3] = left.T * np.sign(np.linalg.det(left))
    wanted = clean @ skin
    states = [UsdSkel.DecomposeTransforms(Vt.Matrix4dArray.FromNumpy(places)) for places in wanted]
    again = np.array([np.array(UsdSkel.MakeTransforms(*state), float) for state in states])
    size = max(1e-9, float(np.ptp(bind[:, 3, :3], axis=0).max()))
    if (np.abs(again - wanted)[..., :3, :3].max() > 2e-3 * np.abs(wanted[..., :3, :3]).max()
            or np.abs(again - wanted)[..., 3, :3].max() > 1e-3 * size):
        return False  # it leans, and a bone cannot
    new = {name: "b%d_%s" % (n, name.split("/")[-1]) for n, name in enumerate(names)}
    old = UsdSkel.BindingAPI(skeleton).GetInheritedAnimationSource()
    movement = UsdSkel.Animation.Define(stage, skeleton.GetPath().AppendChild("qubera_movement"))
    movement.CreateJointsAttr(list(new.values()))
    parts = (movement.CreateTranslationsAttr(), movement.CreateRotationsAttr(),
             movement.CreateScalesAttr())
    for time, state in zip(times, states):
        for part, value in zip(parts, state):
            part.Set(value, time) if len(times) > 1 else part.Set(value)
    for name in ("blendShapes", "blendShapeWeights"):
        held = old.GetAttribute(name) if old else None
        if held and held.HasAuthoredValue():
            kept = movement.GetPrim().CreateAttribute(name, held.GetTypeName(), False)
            if held.GetNumTimeSamples():
                for time in held.GetTimeSamples():
                    kept.Set(held.Get(time), time)
            else:
                kept.Set(held.Get())
    UsdSkel.BindingAPI.Apply(skeleton).CreateAnimationSourceRel().SetTargets([movement.GetPath()])
    about = UsdSkel.Skeleton(skeleton)
    about.GetJointsAttr().Set(list(new.values()))
    if about.GetJointNamesAttr().HasAuthoredValue():
        about.GetJointNamesAttr().Block()
    about.GetBindTransformsAttr().Set(Vt.Matrix4dArray.FromNumpy(clean))
    about.CreateRestTransformsAttr().Set(Vt.Matrix4dArray.FromNumpy(clean))
    for inner in Usd.PrimRange(root):
        order = inner.GetAttribute("skel:joints")
        if order and order.HasAuthoredValue():
            order.Set([new.get(str(name), str(name)) for name in order.Get()])
    return True


def usd_skins(stage):
    """Blender passes over the forms that stand between two others, and over bones that lean. USD
    can work out such a skin itself, point by point."""
    from pxr import Gf, Usd, UsdSkel
    for prim in [prim for prim in stage.Traverse() if prim.IsA(UsdSkel.Root)]:
        inside = list(Usd.PrimRange(prim))
        hard = any(inner.IsA(UsdSkel.BlendShape) and UsdSkel.BlendShape(inner).GetInbetweens()
                   for inner in inside)
        for inner in inside:
            if inner.IsA(UsdSkel.Skeleton) and not hard:
                hard = not usd_bones(stage, prim, inner)
        if not hard:
            continue
        UsdSkel.BakeSkinning(UsdSkel.Root(prim), Gf.Interval.GetFullInterval())
        for inner in inside:  # the points move by themselves now, so let the bones go
            for name in ("skel:skeleton", "skel:blendShapeTargets"):
                if inner.HasRelationship(name):
                    inner.GetRelationship(name).SetTargets([])
            for name in ("skel:blendShapes", "primvars:skel:jointIndices",
                         "primvars:skel:jointWeights"):
                if inner.HasAttribute(name):
                    inner.GetAttribute(name).Block()
        for bones in [inner for inner in inside if inner.IsA(UsdSkel.Skeleton)]:
            if bones.IsValid():
                bones.SetActive(False)


def usd_plain_shapes(stage, made, report):
    """A cube, a ball, a hair and the like come without their material or their color: give it
    back."""
    from pxr import Usd, UsdGeom, UsdShade
    paints = {}
    for prim in Usd.PrimRange.Stage(stage, Usd.TraverseInstanceProxies()):
        if not prim.IsA(UsdGeom.Gprim) or prim.IsA(UsdGeom.Mesh) or prim.IsA(UsdGeom.Points):
            continue
        bound = UsdShade.MaterialBindingAPI(prim).ComputeBoundMaterial()[0]
        material = next((block for block in made.get(str(bound.GetPath()), ())
                         if isinstance(block, bpy.types.Material)), None) if bound else None
        color = UsdGeom.PrimvarsAPI(prim).FindPrimvarWithInheritance("displayColor")
        color = color.ComputeFlattened(Usd.TimeCode.EarliestTime()) if color else None
        for owner in made.get(str(prim.GetPath()), ()):
            if not isinstance(owner, bpy.types.Object) or owner.type not in (
                    "MESH", "CURVE", "CURVES"):
                continue
            if owner.type == "MESH" and not owner.modifiers:
                usd_round(prim, owner.data)
            if any(slot.material for slot in owner.material_slots):
                continue
            if material is None and color:
                paint = tuple(round(float(part), 4) for part in np.mean(color, axis=0))
                material = paints.get(paint) or new_material("Color of " + prim.GetName())
                shader_of(material).inputs["Base Color"].default_value = (*paint, 1)
                paints[paint] = material
                report.colored += 1
            if material is not None:
                owner.data.materials.append(material)


def usd_ties(stage):
    """An older file ties a material or a skeleton to a shape without the mark that USD asks for
    since 2022, and without the mark the tie counts for nothing. So put the mark on."""
    from pxr import UsdShade, UsdSkel
    for prim in stage.TraverseAll():
        if prim.IsInstanceProxy():
            continue
        names = prim.GetAuthoredPropertyNames()
        if any(name.startswith("material:binding") for name in names):
            UsdShade.MaterialBindingAPI.Apply(prim)
        if any(name.startswith(("skel:", "primvars:skel:")) for name in names):
            UsdSkel.BindingAPI.Apply(prim)


def usd_loose(stage, frames):
    """A part can say that it does not follow the group it is in. Maya writes that for a skin that
    its bones already carry. In Blender it would follow, so work out where it is in its group."""
    from pxr import Usd, UsdGeom

    def is_loose(prim):
        return prim.IsA(UsdGeom.Xformable) and UsdGeom.Xformable(prim).GetResetXformStack()

    while True:  # a copy can only be put somewhere by itself when it is no copy any more
        apart = {str(prim.GetPath()) for prim in stage.GetPrototypes()
                 if any(map(is_loose, Usd.PrimRange(prim)))}
        copies = [prim for prim in stage.TraverseAll() if prim.IsInstance() and
                  str(prim.GetPrototype().GetPath()) in apart] if apart else ()
        if not copies:
            break
        for prim in copies:
            prim.SetInstanceable(False)
    loose = [prim for prim in stage.TraverseAll() if is_loose(prim)
             and not prim.GetParent().IsPseudoRoot()]
    if not loose:
        return
    places = {str(prim.GetPath()): [] for prim in loose}
    for frame in frames:
        cache = UsdGeom.XformCache(frame)
        for prim in loose:
            group = cache.GetParentToWorldTransform(prim)
            if abs(group.GetDeterminant()) < 1e-30:  # a group that is folded flat
                group.SetIdentity()
            places[str(prim.GetPath())].append(
                cache.GetLocalToWorldTransform(prim) * group.GetInverse())
    for prim in loose:
        part, found = UsdGeom.Xformable(prim), places[str(prim.GetPath())]
        part.ClearXformOpOrder()
        for name in prim.GetAuthoredPropertyNames():
            if name.startswith("xformOp:"):
                prim.RemoveProperty(name)
        place = part.AddTransformOp()
        if all(one == found[0] for one in found):
            place.Set(found[0])
        else:
            for frame, one in zip(frames, found):
                place.Set(one, frame)


def usd_skeletons(stage):
    """A crowd is one figure that is shown many times, each time in another pose. Blender gives a
    pose to a figure of its own only, so take them apart. A hidden skeleton still moves its skin."""
    from pxr import Usd, UsdGeom, UsdSkel
    for prim in [prim for prim in stage.TraverseAll() if prim.IsInstance()]:
        if any(inner.IsA(UsdSkel.Skeleton) for inner in Usd.PrimRange(
                prim, Usd.TraverseInstanceProxies(Usd.PrimAllPrimsPredicate))):
            prim.SetInstanceable(False)
    for prim in stage.TraverseAll():
        if prim.IsInstanceProxy():
            continue
        if prim.IsA(UsdSkel.Skeleton):
            for name in ("visibility", "purpose"):  # Houdini calls its skeletons a guide
                if prim.GetAttribute(name).HasAuthoredValue():
                    prim.GetAttribute(name).Clear()
            # The movement can hang on a group above the skeleton. Blender only looks at itself.
            source = UsdSkel.BindingAPI(prim).GetInheritedAnimationSource()
            if source and not prim.GetRelationship("skel:animationSource").GetTargets():
                UsdSkel.BindingAPI.Apply(prim).CreateAnimationSourceRel().SetTargets(
                    [source.GetPath()])
        elif prim.IsA(UsdGeom.Mesh) and prim.HasAttribute("primvars:skel:jointIndices"):
            above = prim.GetParent()
            while above and not above.IsPseudoRoot():
                order = above.GetAttribute("skel:joints")
                if order and order.HasAuthoredValue() and not prim.GetAttribute(
                        "skel:joints").HasAuthoredValue():
                    UsdSkel.BindingAPI.Apply(prim).CreateJointsAttr(order.Get())
                above = above.GetParent()


def usd_turns(stage):
    """A bone turns at one speed from key to key, but in Blender a large turn goes fast in its
    middle. So a skeleton with few keys gets one on every frame."""
    from pxr import UsdSkel
    for prim in stage.TraverseAll():
        if not prim.IsA(UsdSkel.Animation) or prim.IsInstanceProxy():
            continue
        turns = UsdSkel.Animation(prim).GetRotationsAttr()
        times = turns.GetTimeSamples()
        if len(times) < 2 or times[-1] - times[0] > MAX_FRAMES:
            continue
        extra, last = {}, np.array(turns.Get(times[0]))
        for before, after in zip(times, times[1:]):
            first, last = last, np.array(turns.Get(after))
            inside = range(math.floor(before + 0.01) + 1, math.ceil(after - 0.01))
            if inside and first.shape == last.shape and first.size and (  # 20 degrees or more
                    np.abs((first * last).sum(axis=-1)).min() < math.cos(math.radians(10))):
                extra.update({frame: turns.Get(frame) for frame in inside})
        for frame, value in extra.items():
            turns.Set(value, frame)


# From the colors that a program works in to those of Blender, and the names of those colors.
WIDE_COLORS = {
    "ACEScg": ((1.70505099, -0.62179212, -0.08325887), (-0.13025642, 1.14080474, -0.01054832),
               (-0.02400336, -0.12896898, 1.15297233)),
    "ACES2065-1": ((2.52168619, -1.13413099, -0.38755520), (-0.27647991, 1.37271909, -0.09623917),
                   (-0.01537806, -0.15297534, 1.16835340)),
    "P3": ((1.22494018, -0.22494018, 0), (-0.04205695, 1.04205695, 0),
           (-0.01963755, -0.07863605, 1.09827360)),
    "Rec.2020": ((1.66049100, -0.58764114, -0.07284986), (-0.12455047, 1.13289990, -0.00834942),
                 (-0.01815076, -0.10057890, 1.11872966))}
# The 24 colors of the card that makers put in a scene to check their colors, as a screen has them.
COLOR_CARD = np.array([int(part, 16) for part in re.findall("..", (
    "735244c29682627a9d576c438580b167bdaad67e2c505ba6c15a635e3c6c9dbc40e0a32e383d96469449af363c"
    "e7c71fbb56950885a1f3f3f2c8c8c8a0a0a07a7a79555555343434"))]).reshape(-1, 3)


def color_space(name):
    """(the name in WIDE_COLORS or None, whether the numbers are those of a screen)."""
    name = re.sub(r"[^a-z0-9]", "", str(name).lower())
    wide = next((space for mark, space in (
        ("acescg", "ACEScg"), ("ap1", "ACEScg"), ("aces2065", "ACES2065-1"), ("ap0", "ACES2065-1"),
        ("p3", "P3"), ("2020", "Rec.2020")) if mark in name), None)
    return wide, ("srgb" in name or "g22" in name or "gamma22" in name) and "lin" not in name


def plain_colors(value, space):
    """A color or a list of colors, in the colors of Blender."""
    wide, screen = space
    found = np.array(value, dtype=np.float64)
    rows = found.reshape(-1, found.shape[-1])
    if screen:
        rows[:, :3] = np.where(rows[:, :3] <= 0.04045, rows[:, :3] / 12.92,
                               ((np.maximum(rows[:, :3], 0) + 0.055) / 1.055) ** 2.4)
    if wide:
        rows[:, :3] = np.maximum(rows[:, :3] @ np.array(WIDE_COLORS[wide]).T, 0)
    if found.ndim == 1:
        return type(value)(*(float(part) for part in rows[0]))
    return type(value).FromNumpy(rows.astype(np.asarray(value).dtype))


def card_says(value):
    """The colors of a scene with a color card in it: only the right ones fit the card."""
    colors = np.unique(np.round(np.array(value, dtype=np.float64)[:, :3], 5), axis=0)
    if not 20 <= len(colors) <= 40:
        return None
    away = {}
    for wide in (None, *WIDE_COLORS):
        light = np.clip(colors @ np.array(WIDE_COLORS[wide]).T if wide else colors, 0, 1)
        screen = np.where(light <= 0.0031308, light * 12.92, 1.055 * light ** (1 / 2.4) - 0.055)
        away[wide] = np.abs(screen[None] * 255 - COLOR_CARD[:, None]).max(2).min(1).mean()
    best = min(away, key=away.get)
    return best if best and away[best] < 3 and away[best] * 3 < away[None] else None


def usd_color_spaces(layer, report):
    """Programs can work in other colors than Blender. The file says so at a color, at a part or
    for the whole scene, and else a color card in the scene does."""
    from pxr import Sdf
    listed, parts, whole = [], {}, None

    def look(place):
        nonlocal whole
        spec = layer.GetAttributeAtPath(place) if place.IsPropertyPath() else None
        if spec is None:
            return
        if spec.name == "renderingColorSpace" and spec.default:
            whole = color_space(spec.default)[0] or whole
        elif spec.name == "colorSpace:name" and spec.default:
            parts[place.GetPrimPath()] = color_space(spec.default)
        elif spec.typeName.role == Sdf.ValueRoleNames.Color:
            listed.append(spec)

    layer.Traverse(Sdf.Path.absoluteRootPath, look)
    card = False
    if whole is None:
        for spec in listed:
            if spec.name == "primvars:displayColor" and spec.default and len(spec.default) >= 24:
                whole = whole or card_says(spec.default)
        card = whole is not None
    report.space = whole
    for spec in listed:
        said = spec.GetInfo("colorSpace") if spec.HasInfo("colorSpace") else ""
        space, above = color_space(said) if said else None, spec.path.GetPrimPath()
        while space is None and parts and not above.isEmpty and above != Sdf.Path.absoluteRootPath:
            space, above = parts.get(above), above.GetParentPath()
        space = space or (whole, False)
        if not any(space):
            continue
        spec.ClearInfo("colorSpace")
        if spec.default is not None:
            spec.default = plain_colors(spec.default, space)
        for moment in layer.ListTimeSamplesForPath(spec.path):
            layer.SetTimeSample(spec.path, moment, plain_colors(
                layer.QueryTimeSample(spec.path, moment), space))
    if whole:
        report.say("notes", "the colors in this file are %s colors%s, and the scene shows them as "
                   "they were chosen" % (whole, ", as its color card says" if card else ""))


def usd_colors(stage):
    """A plain color can stand on a group. Put it on the shapes in the group, for Blender."""
    from pxr import Usd, UsdGeom
    apart = [prim for prim in stage.TraverseAll() if prim.IsInstance() and
             UsdGeom.PrimvarsAPI(prim).FindPrimvarWithInheritance("displayColor").HasValue()]
    for prim in apart if len(apart) <= 3000 else ():  # each copy has a color of its own
        prim.SetInstanceable(False)
    for prim in stage.TraverseAll():
        if not prim.IsA(UsdGeom.Mesh) or prim.IsInstanceProxy():
            continue
        api = UsdGeom.PrimvarsAPI(prim)
        if not api.GetPrimvar("displayColor").HasValue():
            above = api.FindPrimvarWithInheritance("displayColor")
            color = above.ComputeFlattened(Usd.TimeCode.EarliestTime()) if above else None
            if color:
                api.CreatePrimvar("displayColor", above.GetTypeName(), "constant").Set(color[:1])


def usd_visibility(stage, frames):
    """Things that come and go. Blender only reads that they are there, so remember when."""
    from pxr import UsdGeom
    found = {}
    for prim in stage.TraverseAll():
        attribute = prim.GetAttribute("visibility") if prim.IsA(UsdGeom.Imageable) else None
        if attribute and attribute.GetNumTimeSamples() and not prim.IsInstanceProxy():
            seen = [attribute.Get(frame) != "invisible" for frame in frames]
            if any(seen):
                attribute.Clear()
                attribute.Set("inherited")
                if not all(seen):
                    found[str(prim.GetPath())] = seen
            else:
                attribute.Clear()
                attribute.Set("invisible")
    return found


def usd_subdivision(stage):
    """Smooth a shape only when its maker asked for it, and gave no normals of the flat form."""
    from pxr import UsdGeom
    for prim in stage.TraverseAll():
        if prim.IsA(UsdGeom.Mesh) and not prim.IsInstanceProxy():
            mesh = UsdGeom.Mesh(prim)
            scheme = mesh.GetSubdivisionSchemeAttr()
            normals = mesh.GetNormalsAttr().HasAuthoredValue() or prim.GetAttribute(
                "primvars:normals").HasAuthoredValue()
            faces = mesh.GetFaceVertexCountsAttr().Get()
            if (normals or not scheme.HasAuthoredValue() or scheme.Get() != "catmullClark"
                    or len(faces or ()) > 100000):
                scheme.Set("none")


# What the shaders of other render programs call the settings that a preview needs.
SHADER_NAMES = {
    "color": "basecolor diffusecolor diffusereflectioncolor diffusecolorconstant albedo diffuse "
             "diffusetint kd color glasscolor basecolortexture diffusetexture albedotexture",
    "color_weight": "base baseweight basecolorweight diffuseweight diffusegain",
    "metallic": "metalness basemetalness metallic reflmetalness metallicconstant metallictexture",
    "roughness": "specularroughness roughness reflroughness reflectionroughness rough "
                 "reflectionroughnessconstant reflectionroughnesstexture frostingroughness",
    "gloss": "reflectglossiness reflectionglossiness glossiness hilightglossiness",
    "ior": "specularior reflior ior glassior refractior",
    "opacity": "opacity opacitycolor geometryopacity presence opacityconstant opac cutoutopacity "
               "alpha",
    "emission": "emissioncolor emissivecolor emitcolor glowcolor selfillumination emissive",
    "emission_weight": "emission emissionweight emissionluminance emissiveintensity emitint "
                       "glowgain",
    "coat": "coat coatweight clearcoat clearcoatweight",
    "coat_roughness": "coatroughness clearcoatroughness",
    "normal": "normal normalcamera normalmap normalmaptexture bumpinput geometrynormal basenormal",
}
SHADER_KEYS = {name: key for key, listed in SHADER_NAMES.items() for name in listed.split()}
SOCKETS = {  # and where they go in Blender
    "color": "Base Color", "metallic": "Metallic", "roughness": "Roughness", "ior": "IOR",
    "opacity": "Alpha", "emission": "Emission Color", "coat": "Coat Weight",
    "coat_roughness": "Coat Roughness", "normal": "Normal"}
MAKERS = (("arnold", "Arnold"), ("redshift", "Redshift"), ("rs", "Redshift"), ("vray", "V-Ray"),
          ("octane", "Octane"), ("pxr", "RenderMan"), ("ri", "RenderMan"), ("mdl", "MDL"),
          ("karma", "Karma"), ("kma", "Karma"), ("mtlx", "MaterialX"), ("nd_", "MaterialX"),
          ("houdini", "Houdini"))


def usd_materials(stage, report):
    """Give a material that was made for another render program the plain preview form that Blender
    reads: its color, metal, roughness, glass and pictures."""
    from pxr import Sdf, Usd, UsdGeom, UsdShade
    coordinates, makers, more, woven, patterns = {}, {}, {}, {}, []
    for prim in Usd.PrimRange.Stage(stage, Usd.TraverseInstanceProxies()):
        if prim.IsA(UsdGeom.Mesh):
            bound = UsdShade.MaterialBindingAPI(prim).ComputeBoundMaterial()[0]
            if bound:
                for primvar in UsdGeom.PrimvarsAPI(prim).GetPrimvars():
                    if "TexCoord2" in str(primvar.GetTypeName()) or (
                            primvar.GetPrimvarName() in ("st", "uv", "UVMap", "map1")):
                        coordinates.setdefault(bound.GetPath(), primvar.GetPrimvarName())
                        break
    for prim in stage.TraverseAll():
        if not prim.IsA(UsdShade.Material) or prim.IsInstanceProxy():
            continue
        material = UsdShade.Material(prim)
        surface, maker = usd_surface(material)
        if surface is None or maker is None:
            continue
        look, settings = usd_look(surface, maker)
        path = prim.GetPath()
        shader = UsdShade.Shader.Define(stage, path.AppendChild("qubera_preview"))
        shader.CreateIdAttr("UsdPreviewSurface")
        for name, (value, picture) in look.items():
            kind = {"diffuseColor": Sdf.ValueTypeNames.Color3f, "normal":
                    Sdf.ValueTypeNames.Normal3f, "emissiveColor": Sdf.ValueTypeNames.Color3f}.get(
                        name, Sdf.ValueTypeNames.Float)
            entry = shader.CreateInput(name, kind)
            if picture is None:
                entry.Set(value)
                continue
            reader = UsdShade.Shader.Define(stage, path.AppendChild("qubera_uv"))
            reader.CreateIdAttr("UsdPrimvarReader_float2")
            reader.CreateInput("varname", Sdf.ValueTypeNames.String).Set(
                str(coordinates.get(path, "st")))
            texture = UsdShade.Shader.Define(stage, path.AppendChild("qubera_" + name))
            texture.CreateIdAttr("UsdUVTexture")
            texture.CreateInput("file", Sdf.ValueTypeNames.Asset).Set(picture)
            texture.CreateInput("st", Sdf.ValueTypeNames.Float2).ConnectToSource(
                reader.ConnectableAPI(), "result")
            for side in ("wrapS", "wrapT"):
                texture.CreateInput(side, Sdf.ValueTypeNames.Token).Set("repeat")
            color = kind == Sdf.ValueTypeNames.Color3f
            texture.CreateInput("sourceColorSpace", Sdf.ValueTypeNames.Token).Set(
                "sRGB" if color and not picture.path.lower().endswith((".exr", ".hdr")) else "raw")
            if name == "normal":
                texture.CreateInput("scale", Sdf.ValueTypeNames.Float4).Set((2, 2, 2, 1))
                texture.CreateInput("bias", Sdf.ValueTypeNames.Float4).Set((-1, -1, -1, 0))
            entry.ConnectToSource(texture.ConnectableAPI(), "rgb" if kind in (
                Sdf.ValueTypeNames.Color3f, Sdf.ValueTypeNames.Normal3f) else "r")
        material.CreateSurfaceOutput().ConnectToSource(shader.ConnectableAPI(), "surface")
        makers.setdefault(maker, []).append(prim.GetName())
        more[str(path)] = usd_more(material, surface, report)
        if str(surface.GetIdAttr().Get()).startswith("ND_"):
            settings.pop("pattern", None)
            if usd_woven(surface):
                woven[str(path)] = str(surface.GetPath()), usd_woven(surface)
        patterns += [prim.GetName()] if settings.pop("pattern", None) else []
    if patterns:
        report.say("lost", "the computed pattern of %s, with its middle color in its place"
                   % names(patterns))
    if report.raised:
        report.say("lost", "the displacement of %s" % names(report.raised))
    for maker, listed in makers.items():
        report.say("notes", "%s made for %s (%s): color, metal, roughness, glass%s came along" % (
            count(len(listed), "material") + (" was" if len(listed) == 1 else " were"), maker,
            names(listed), ", textures and patterns" if maker == "MaterialX" else " and textures"))
    return more, woven


def usd_look(surface, maker):
    """({setting of the plain preview form: (value, picture)}, what the shader says) for a shader
    of any render program."""
    settings, found = usd_settings(surface), {}

    def plain(key, otherwise):
        value = settings.get(key, (None, None))[0]
        if value is None:
            return otherwise
        return float(sum(value) / len(value)) if hasattr(value, "__len__") else float(value)

    def put(name, setting, scale=1.0):
        value, picture = setting
        if picture:
            found[name] = None, picture
        elif value is not None:
            numbers = [float(v) * scale for v in (value if hasattr(value, "__len__") else [value])]
            found[name] = (tuple((numbers * 3)[:3]) if name.endswith("Color") else
                           sum(numbers[:3]) / len(numbers[:3])), None

    look, through = settings.get("color", (GRAY[:3], None)), usd_glass(surface)
    if through and not look[1]:  # glass has a color of its own
        much, tint = through
        look = [a * (1 - much) + b * much for a, b in zip(look[0], tint)], None
    put("diffuseColor", look, plain("color_weight", 1.0) if not through else 1.0)
    put("metallic", settings.get("metallic", (0.0, None)))
    if "gloss" in settings and "roughness" not in settings:
        put("roughness", (1 - plain("gloss", 0.5), None))
    else:
        put("roughness", settings.get("roughness", (0.5, None)))
    if "ior" in settings and plain("ior", 1.5) >= 1:
        put("ior", (plain("ior", 1.5), None))
    if settings.get("normal", (None, None))[1]:
        put("normal", settings["normal"])
    if "opacity" in settings:
        put("opacity", settings["opacity"])
    if "coat" in settings:
        put("clearcoat", settings["coat"])
        put("clearcoatRoughness", settings.get("coat_roughness", (0.1, None)))
    glow = plain("emission_weight", 0.0 if maker == "Redshift" else 1.0)
    if "emission" in settings and glow > 0:
        put("emissiveColor", settings["emission"], min(glow, 100.0))
    return found, settings


# The settings of the plain preview form, by the name that Blender has for them.
PREVIEW = {
    "diffuseColor": "Base Color", "metallic": "Metallic", "roughness": "Roughness", "ior": "IOR",
    "opacity": "Alpha", "clearcoat": "Coat Weight", "clearcoatRoughness": "Coat Roughness",
    "emissiveColor": "Emission Color"}


def usd_fades(stage, frames, report):
    """Settings of a material that change during the film. Blender reads them once, so the file
    gets the first of them. Returns ({setting in the file: its values}, {material: {setting in
    Blender: its values}}, {material: [how its texture shifts]})."""
    from pxr import Sdf, UsdShade
    moving, owners, shifts = {}, {}, {}
    for prim in stage.TraverseAll():
        if prim.IsInstanceProxy() or not (
                prim.IsA(UsdShade.Shader) or prim.IsA(UsdShade.NodeGraph)):
            continue
        above = prim
        while above and not above.IsA(UsdShade.Material):
            above = above.GetParent()
        fades = {}
        for entry in UsdShade.ConnectableAPI(prim).GetInputs():
            setting = entry.GetAttr()
            if setting.GetNumTimeSamples() < 2:
                continue
            values = [setting.Get(frame) for frame in frames]
            setting.Clear()
            setting.Set(values[0])
            if not above or all(value == values[0] for value in values):
                continue
            if isinstance(values[0], Sdf.AssetPath):
                report.say("lost", "the texture of %s that changes during the film, with the first "
                           "one in its place" % short(above.GetName()))
                continue
            moving[str(setting.GetPath())] = values
            fades[entry.GetBaseName()] = values
            owners.setdefault(str(above.GetPath()), []).append((setting, values))
        if fades and UsdShade.Shader(prim).GetIdAttr().Get() == "UsdTransform2d":
            first = {name: UsdShade.Shader(prim).GetInput(name) for name in (
                "translation", "rotation", "scale")}
            shifts.setdefault(str(above.GetPath()), []).append((
                {name: entry.Get() for name, entry in first.items() if entry}, fades))
    looks = {}
    for place, settings in owners.items():
        material, states = UsdShade.Material(stage.GetPrimAtPath(place)), []
        for number in range(len(frames)):
            for setting, values in settings:
                setting.Set(values[number])
            surface, maker = usd_surface(material)
            if surface is None:
                break
            look = {PREVIEW[name]: value for name, (value, picture) in usd_look(
                surface, maker)[0].items() if name in PREVIEW and picture is None}
            look.update((name, value) for name, (value, picture) in usd_more(
                material, surface).items() if picture is None)
            states.append(look)
        for setting, values in settings:
            setting.Set(values[0])
        for name in set.intersection(*map(set, states)) if states else ():
            values = [state[name] for state in states]
            if any(value != values[0] for value in values):
                looks.setdefault(place, {})[name] = values
    return moving, looks, shifts


def fade(made, looks, shifts, frames):
    """Let the settings of a material change as they do in the file."""
    for place in {**looks, **shifts}:
        for material in made.get(place, ()):
            shader = shader_of(material) if isinstance(material, bpy.types.Material) else None
            if shader is None:
                continue
            tree = material.node_tree
            for name, values in looks.get(place, {}).items():
                entry = shader.inputs.get(name)
                if entry is None or entry.is_linked:
                    continue
                if name == "Emission Color" and not shader.inputs["Emission Strength"].is_linked:
                    shader.inputs["Emission Strength"].default_value = 1.0
                animate(tree, None, frames, [[*value, 1.0] if hasattr(value, "__len__") else value
                                             for value in values], entry=entry)
            spots = [node for node in tree.nodes if node.bl_idname == "ShaderNodeMapping"]
            for first, fades in shifts.get(place, ()):
                node = next((node for node in spots if all(
                    abs(a - b) < 1e-4 for a, b in zip(node.inputs["Location"].default_value,
                                                      first.get("translation") or (0, 0)))),
                            None)
                if node is None:
                    continue
                spots.remove(node)
                for name, values in fades.items():
                    if name == "rotation":
                        values = [(0, 0, math.radians(value)) for value in values]
                    else:
                        values = [(*value, 0 if name == "translation" else 1) for value in values]
                    animate(tree, None, frames, values, entry=node.inputs[
                        {"translation": "Location", "rotation": "Rotation"}.get(name, "Scale")])


# Settings of the Principled BSDF that the plain preview form does not have.
MORE = {
    "transmission": "Transmission Weight", "transmissionweight": "Transmission Weight",
    "refrweight": "Transmission Weight", "refractiongain": "Transmission Weight",
    "subsurface": "Subsurface Weight", "subsurfaceweight": "Subsurface Weight",
    "subsurfacescale": "Subsurface Scale", "sheen": "Sheen Weight", "sheenweight": "Sheen Weight",
    "fuzzweight": "Sheen Weight", "sheenroughness": "Sheen Roughness",
    "fuzzroughness": "Sheen Roughness", "thinfilmthickness": "Thin Film Thickness",
    "thinfilmior": "Thin Film IOR", "specularanisotropy": "Anisotropic",
}


def usd_glass(shader):
    """(how much light goes through, the color it gets) of a shader that mixes glass with its own
    color, or None."""
    found = {simple(entry.GetBaseName()): entry for entry in shader.GetInputs()}
    for much, tint in (("transmission", "transmissioncolor"), ("refrweight", "refrcolor"),
                       ("transmissionweight", "transmissioncolor")):
        value = usd_value(found[much])[0] if much in found else None
        if isinstance(value, (int, float)) and value > 0:
            color = usd_value(found[tint])[0] if tint in found else None
            return min(1.0, value), tuple(color) if hasattr(color, "__len__") else (1.0, 1.0, 1.0)
    return None


def usd_more(material, shader, report=None):
    """What else the shader sets, by the name that Blender has for it: (value, picture)."""
    found, shine = {}, {}
    for entry in shader.GetInputs():
        name = simple(entry.GetBaseName())
        value, picture = usd_value(entry)
        if name in MORE and (picture or isinstance(value, (int, float))):
            found[MORE[name]] = value, picture
        elif name in ("specular", "specularweight") and isinstance(value, (int, float)) and (
                0 <= value < 1 and "disney" not in str(shader.GetIdAttr().Get())):
            shine["Specular IOR Level"] = value / 2, None
        elif name == "coatcolor" and hasattr(value, "__len__") and not picture:
            shine["Coat Tint"] = (*value, 1.0), None
    if report and any(output.GetBaseName().split(":")[-1] == "displacement"
                      and output.HasConnectedSource() for output in material.GetOutputs()):
        report.raised.append(material.GetPrim().GetName())
    weights = [name for name, (value, picture) in found.items()
               if name.endswith(("Weight", "Thickness", "tropic")) and (picture or value > 0.001)]
    return dict(shine, **{name: setting for name, setting in found.items() if any(
        name.split()[0] == weight.split()[0] for weight in weights)})


def add_more(stage, made, more, work):
    """Give the materials in Blender the settings that the preview form does not have."""
    for place, settings in more.items():
        for material in made.get(place, ()):
            shader = shader_of(material) if isinstance(material, bpy.types.Material) else None
            for name, (value, picture) in settings.items() if shader else ():
                if name not in shader.inputs:
                    continue
                if not picture:
                    shader.inputs[name].default_value = value
                    continue
                image = load_texture(picture.path, work)
                if image is None:
                    continue
                tree = material.node_tree
                node = tree.nodes.new("ShaderNodeTexImage")
                node.image = image
                node.image.colorspace_settings.name = "Non-Color"
                node.location = (-600, -300 - 280 * len(tree.nodes))
                tree.links.new(node.outputs["Color"], shader.inputs[name])
                place_on = next((link.from_socket for link in tree.links
                                 if link.to_node.bl_idname == "ShaderNodeTexImage"
                                 and link.to_socket.name == "Vector"), None)
                if place_on:
                    tree.links.new(place_on, node.inputs["Vector"])


def usd_surface(material):
    """The shader behind a material, and the render program that it was made for. The maker is
    None when Blender can read the material itself."""
    from pxr import UsdShade

    def says(shader):
        """How many settings come from a texture or a pattern."""
        return sum(1 for entry in shader.GetInputs() if entry.HasConnectedSource()
                   and simple(entry.GetBaseName()) in SHADER_KEYS)

    found, preview = [], None
    for output in material.GetSurfaceOutputs() + [
            o for o in material.GetOutputs() if o.GetBaseName() in ("mtl", "bxdf", "surface")]:
        for source in output.GetConnectedSources()[0]:
            prim = source.source.GetPrim()
            shader = UsdShade.Shader(prim)
            if not shader:
                continue
            name = str(shader.GetIdAttr().Get() or "") or str(
                shader.GetSourceAssetSubIdentifier("mdl") or "mdl")
            if name == "UsdPreviewSurface":
                preview = shader
                continue
            where = (output.GetFullName() + " " + name).lower().replace(":", " ").split()
            maker = next((known for mark, known in MAKERS
                          for part in where if part.startswith(mark)), "another program")
            found.append((shader, maker))
    if preview:  # Houdini writes one that leaves out the patterns
        found.sort(key=lambda one: one[1] != "MaterialX")
        if not found or found[0][1] != "MaterialX" or says(found[0][0]) <= says(preview):
            return preview, None
    return found[0] if found else (None, None)


def simple(name):
    return re.sub(r"[^a-z0-9]", "", name.lower())


def usd_settings(shader):
    """{key: (value, picture)} of a shader of any render program. "pattern" is there when a color
    is computed from something else than a picture."""
    settings = {}
    for entry in shader.GetInputs():
        key = SHADER_KEYS.get(simple(entry.GetBaseName()))
        value, picture = usd_value(entry) if key else (None, None)
        if key and picture is None and not (value is not None and is_plain(entry)):
            settings["pattern"] = True
            if key == "color":
                value = usd_pattern_color(entry)
        if value is None and picture is None or key == "color" and picture is None and not (
                hasattr(value, "__len__")):
            continue
        old = settings.get(key)
        if old is None or picture and not old[1]:
            settings[key] = (value, picture)
    kind, library = str(shader.GetIdAttr().Get()), mtlx_library()
    definition = library.getNodeDef({
        "arnold:standard_surface": "ND_standard_surface_surfaceshader",
        "arnold:openpbr_surface": "ND_open_pbr_surface_surfaceshader"}.get(
            kind, kind)) if library else None
    for entry in definition.getActiveInputs() if definition else ():  # what the file leaves out
        key = SHADER_KEYS.get(simple(entry.getName()))
        if key and key not in settings and entry.getValue() is not None:
            settings[key] = as_number(entry.getValue()), None
    if "unlit" in kind:
        settings["color"] = (0.0, 0.0, 0.0), None
    return settings


def usd_woven(surface):
    """The settings of a MaterialX surface that come from a pattern: (setting, its weight, where
    it goes in Blender)."""
    entries, coat = {}, {"coatnormal": "Coat Normal", "geometrycoatnormal": "Coat Normal"}
    for entry in surface.GetInputs():
        name = simple(entry.GetBaseName())
        entries.setdefault(SHADER_KEYS.get(name) or MORE.get(name) or coat.get(name), entry)
    found = []
    for key, entry in entries.items():
        socket, weight = SOCKETS.get(key, key), entries.get("%s_weight" % key)
        if socket is None or key.endswith("_weight"):
            continue
        much = usd_value(weight)[0] if weight else None
        if key == "emission" and is_direct(weight) and not much:
            continue
        if not is_direct(entry) or not is_direct(weight) or (
                key == "color" and much not in (None, 1) and usd_value(entry)[1]):
            found.append((entry.GetBaseName(), weight.GetBaseName() if weight else None, socket))
    return found


def is_plain(entry, depth=0):
    """Whether an input is one value, that may come from an input higher up."""
    from pxr import UsdShade
    sources = entry.GetConnectedSources()[0]
    return not sources or depth < 12 and all(
        is_plain(source.source.GetInput(source.sourceName), depth + 1)
        if source.sourceType == UsdShade.AttributeType.Input else
        is_plain(source.source.GetOutput(source.sourceName), depth + 1)
        if source.source.GetPrim().IsA(UsdShade.NodeGraph) else
        "constant" in str(UsdShade.Shader(source.source.GetPrim()).GetIdAttr().Get()).lower()
        for source in sources)


def usd_pattern_color(entry):
    """The middle of the colors that a pattern is made of."""
    todo, seen, colors = [entry], set(), []
    for one in todo:  # it grows while it is read
        for source in one.GetConnectedSources()[0]:
            place = source.source.GetPath()
            if place in seen or len(seen) > 400:
                continue
            seen.add(place)
            for other in [*source.source.GetInputs(), *source.source.GetOutputs()]:
                if other.HasConnectedSource():
                    todo.append(other)
                elif "color" in str(other.GetTypeName()).lower() and hasattr(other, "Get") and (
                        other.Get() is not None):
                    colors.append([float(part) for part in other.Get()][:3])
    colors = [color for color in colors if len(color) == 3 and 0 < max(color) <= 1]
    return tuple(np.mean(colors, axis=0).tolist()) if colors else None


# Steps in a material that keep a value more or less as it is.
PASSES = re.compile(r"constant|convert|swizzle|separate|combine|extract|normal|bump|image|texture|"
                    r"range|correct|clamp|multiply|gain|gamma|mix|dot|surface|file|sampler|"
                    r"tiled|triplanar|place|remap|color", re.I)


def usd_value(entry, depth=0):
    """The value of an input, and the picture behind it when there is one."""
    from pxr import Sdf, UsdShade
    if depth > 12:
        return None, None
    value = entry.Get() if hasattr(entry, "Get") else None
    if isinstance(value, Sdf.AssetPath):
        return None, value if _is_picture(value.path.rstrip("]")) else None
    value = None if isinstance(value, (str, bool)) else value
    for source in entry.GetConnectedSources()[0]:
        prim = source.source.GetPrim()
        inputs = source.source.GetInputs()
        if source.sourceType == UsdShade.AttributeType.Input:
            inputs = [source.source.GetInput(source.sourceName)]
        elif prim.IsA(UsdShade.NodeGraph):
            inputs = [source.source.GetOutput(source.sourceName)]
        elif not PASSES.search(str(UsdShade.Shader(prim).GetIdAttr().Get() or prim.GetName())):
            inputs = [other for other in inputs if other.HasConnectedSource()]
        values = [usd_value(other, depth + 1) for other in inputs if other]
        picture = next((picture for _, picture in values if picture), None)
        if picture:
            return None, picture
        if inputs and source.sourceType == UsdShade.AttributeType.Input or (
                prim.IsA(UsdShade.NodeGraph)):
            value = values[0][0] if values else None
        else:
            known = [found for found, _ in values if found is not None]
            value = next((found for found in known if hasattr(found, "__len__")),
                         known[0] if known else None)
    return value, None


# Patterns of MaterialX ---------------------------------------------------------------------

STEPS = {  # what Blender calls the steps of MaterialX that work on numbers
    "add": "ADD", "subtract": "SUBTRACT", "multiply": "MULTIPLY", "divide": "DIVIDE",
    "modulo": "FLOORED_MODULO", "power": "POWER", "safepower": "POWER", "min": "MINIMUM",
    "max": "MAXIMUM", "absval": "ABSOLUTE", "sign": "SIGN", "floor": "FLOOR", "ceil": "CEIL",
    "round": "ROUND", "fract": "FRACT", "sin": "SINE", "cos": "COSINE", "tan": "TANGENT",
    "asin": "ARCSINE", "acos": "ARCCOSINE", "atan2": "ARCTAN2", "sqrt": "SQRT",
    "exp": "EXPONENT", "ln": "LOGARITHM"}
WIDE_STEPS = {"ADD", "SUBTRACT", "MULTIPLY", "DIVIDE", "MINIMUM", "MAXIMUM", "ABSOLUTE", "FLOOR",
              "CEIL", "SINE", "COSINE", "TANGENT"}  # these also take a color or a place at once
MIXES = {"screen": "SCREEN", "overlay": "OVERLAY", "difference": "DIFFERENCE"}
KIND = re.compile(r"(?:_(?:float|integer|boolean|string|filename|color[34]|vector[234]|matrix\d\d)"
                  r"(?:[A-Z]+)?)+(?:_\d+)?$")
LETTERS = {"r": 0, "x": 0, "g": 1, "y": 1, "b": 2, "z": 2}


def mtlx_library(kept=[]):
    """What MaterialX says about its own steps. It comes with Blender."""
    if not kept:
        try:
            import MaterialX
            kept.append(MaterialX.createDocument())
            MaterialX.loadLibraries(["libraries/stdlib", "libraries/pbrlib", "libraries/bxdf"],
                                    MaterialX.getDefaultDataSearchPath(), kept[0])
        except Exception:  # then the steps that are known here have to do
            kept[:] = [None]
    return kept[0]


def as_number(value):
    """A number, a row of numbers, a text or the path of a file, from USD or MaterialX."""
    if isinstance(value, (bool, int, float)):
        return float(value)
    if hasattr(value, "asTuple"):
        value = value.asTuple()
    if hasattr(value, "__len__") and not isinstance(value, str) and len(value) <= 4:
        return tuple(float(part) for part in value)
    return value


def is_socket(value):
    return isinstance(value, bpy.types.NodeSocket)


class Pattern:
    """Makes the pattern of a MaterialX material with nodes of Blender. A step that Blender does
    not have is made from smaller steps, which the library of MaterialX tells."""

    def __init__(self, material, report, work, frames, size, moving):
        self.tree, self.name, self.moving = material.node_tree, material.name, moving
        self.report, self.work, self.frames, self.size = report, work, frames, size
        self.made, self.unknown, self.first = {}, [], set(self.tree.nodes)

    # Reading what the file says

    def read(self, entry):
        """What comes into a setting: a value that stays the same, or a socket."""
        from pxr import UsdShade
        sources = entry.GetConnectedSources()[0] if entry else ()
        if not sources:
            if entry and str(entry.GetAttr().GetPath()) in self.moving:
                return self.moves(str(entry.GetAttr().GetPath()))
            return as_number(entry.Get()) if hasattr(entry, "Get") else None
        source, name = sources[0].source, sources[0].sourceName
        if sources[0].sourceType == UsdShade.AttributeType.Input:
            return self.read(source.GetInput(name))
        if source.GetPrim().IsA(UsdShade.NodeGraph):
            return self.read(source.GetOutput(name))
        shader = UsdShade.Shader(source.GetPrim())

        def given(setting):
            found = shader.GetInput(setting)
            return self.read(found) if found else None

        def space(setting):
            found = shader.GetInput(setting)
            return str(found.GetAttr().GetColorSpace() or "") if found else ""

        return self.step(str(shader.GetPath()), str(shader.GetIdAttr().Get()), given, name, space)

    def moves(self, place):
        """A value that changes during the film."""
        if place not in self.made:
            values = [as_number(value) for value in self.moving[place]]
            wide = hasattr(values[0], "__len__")
            node = self.tree.nodes.new("ShaderNodeCombineXYZ" if wide else "ShaderNodeValue")
            for number, entry in enumerate(node.inputs if wide else node.outputs):
                animate(self.tree, None, self.frames, [
                    (*value, 0.0, 0.0)[number] if wide else value for value in values], entry=entry)
            self.made[place] = node.outputs[0]
        return self.made[place]

    def inside(self, key, graph, name, given, output):
        """The same for a step of the library, which is made of other steps."""
        node = graph.getNode(name)

        def find(setting):
            entry = node.getInput(setting)
            if entry is None:
                return None
            if entry.getInterfaceName():
                return given(entry.getInterfaceName())
            if entry.getNodeName():
                return self.inside(key, graph, entry.getNodeName(), given, entry.getOutputString())
            return as_number(entry.getValue())

        definition = node.getNodeDef()
        kind = definition.getName() if definition else "ND_" + node.getCategory()
        return self.step(key + "/" + name, kind, find, output)

    def step(self, key, kind, given, output, space=lambda setting: ""):
        if key not in self.made:
            if len(self.made) > 3000:
                raise ValueError("a pattern of more than 3000 steps")
            self.made[key] = None  # when it leads back to itself
            self.made[key] = self.make(key, kind, given, space)
        found = self.made[key]
        if isinstance(found, dict):
            return found.get(output, next(iter(found.values())))
        return found

    def place(self, name):
        """The place on a shape that a step starts from."""
        if name not in self.made:
            kind, output = {
                "UV0": ("ShaderNodeUVMap", "UV"), "Pobject": ("ShaderNodeTexCoord", "Object"),
                "Nobject": ("ShaderNodeTexCoord", "Normal"),
                "Pworld": ("ShaderNodeNewGeometry", "Position"),
                "Nworld": ("ShaderNodeNewGeometry", "Normal"),
                "Tworld": ("ShaderNodeNewGeometry", "Tangent")}.get(name, ("ShaderNodeUVMap", "UV"))
            self.made[name] = self.tree.nodes.new(kind).outputs[output]
        return self.made[name]

    # Making nodes

    def feed(self, socket, value):
        if is_socket(value):
            self.tree.links.new(value, socket)
        elif value is not None and not isinstance(value, str):
            wide = hasattr(socket.default_value, "__len__")
            numbers = list(value) if hasattr(value, "__len__") else [value] * 3
            if wide:
                size = len(socket.default_value)
                socket.default_value = (numbers + [0.0, 0.0, 1.0][len(numbers) - 1:] + [1.0])[
                    :size] if len(numbers) < size else numbers[:size]
                return
            number = sum(numbers[:3]) / len(numbers[:3])
            socket.default_value = number
            if abs(socket.default_value - number) > 1e-4 * max(1, abs(number)):
                node = self.tree.nodes.new("ShaderNodeValue")  # past what the field takes by hand
                node.outputs[0].default_value = number
                self.tree.links.new(node.outputs[0], socket)

    def node(self, kind, inputs, output=0, **settings):
        node = self.tree.nodes.new(kind)
        for name, value in settings.items():
            setattr(node, name, value)
        for name, value in inputs.items():
            self.feed(node.inputs[name], value)
        return node.outputs[output]

    def math(self, how, *values, wide=False):
        """One step on numbers. With WIDE they are colors or places."""
        if not wide:
            if how == "LOGARITHM":
                values = (values[0], math.e)
            return self.node("ShaderNodeMath", dict(enumerate(values)), operation=how)
        if how in WIDE_STEPS:
            return self.node("ShaderNodeVectorMath", dict(enumerate(values)), operation=how)
        rows = [self.parts(value) for value in values]
        return self.join(*(self.math(how, *(row[n] for row in rows)) for n in range(3)))

    def parts(self, value):
        if is_socket(value):
            node = self.tree.nodes.new("ShaderNodeSeparateXYZ")
            self.feed(node.inputs[0], value)
            return list(node.outputs)
        return (list(value) + [0.0, 0.0])[:3] if hasattr(value, "__len__") else [value] * 3

    def join(self, *parts):
        return self.node("ShaderNodeCombineXYZ", dict(enumerate(parts)))

    def mix(self, low, high, share, wide, clamp=False):
        """From LOW to HIGH. SHARE is a number, or one for each part of a color."""
        kind = "VECTOR" if wide else "FLOAT"
        node = self.tree.nodes.new("ShaderNodeMix")
        node.data_type, node.clamp_factor = kind, clamp
        apart = wide and (share.type in ("VECTOR", "RGBA") if is_socket(share) else
                          hasattr(share, "__len__"))
        if apart:
            node.factor_mode = "NON_UNIFORM"
        open_ones = [socket for socket in node.inputs if socket.enabled]
        for socket, value in zip(open_ones, (share, low, high)):
            self.feed(socket, value)
        return next(socket for socket in node.outputs if socket.enabled)

    def make(self, key, kind, given, space):
        """The nodes for one step, and what comes out of it."""
        name = KIND.sub("", kind[3:] if kind.startswith("ND_") else kind)
        types = re.findall(r"float|integer|boolean|string|color[34]|vector[234]", kind)
        wide = bool(types) and types[-1][:5] in ("color", "vecto")
        flat = types[:1] == ["vector2"] and name in ("dotproduct", "magnitude", "distance",
                                                     "normalize", "convert")
        library = mtlx_library()
        definition = library.getNodeDef(kind) if library else None

        def value(setting, otherwise=None):
            found = given(setting)
            entry = definition.getActiveInput(setting) if found is None and definition else None
            if entry is not None:
                found = as_number(entry.getValue()) if entry.getValue() is not None else (
                    self.place(entry.getDefaultGeomPropString())
                    if entry.getDefaultGeomPropString() else None)
            if flat and is_socket(found):  # the third number of a place on a flat map says nothing
                found = self.math("MULTIPLY", found, (1.0, 1.0, 0.0), wide=True)
            return otherwise if found is None else found

        if name in STEPS:
            alone = definition and definition.getActiveInput("in") or given("in") is not None
            settings = ("in",) if alone else ("iny", "inx") if given("iny") is not None else (
                "in1", "in2")
            return self.math(STEPS[name], *(value(setting, 0.0) for setting in settings), wide=wide)
        if name in ("constant", "dot", "convert", "transformpoint", "transformvector",
                    "transformnormal", "transformcolor"):
            return value("value" if name == "constant" else "in")
        if name == "texcoord":
            return self.place("UV0")
        if name in ("position", "normal", "tangent"):
            world = value("space", "object") == "world"
            return self.place({"position": "P", "normal": "N", "tangent": "T"}[name] + (
                "world" if world or name == "tangent" else "object"))
        if name in ("geompropvalue", "geompropvalueuniform", "geomcolor", "UsdPrimvarReader"):
            return self.node("ShaderNodeAttribute", {}, 2 if not wide else 0 if "color" in types[-1]
                             else 1, attribute_name=str(
                                 value("geomprop") or value("varname") or "displayColor"))
        if name in ("image", "UsdUVTexture"):
            return self.texture(value, wide, space, name == "UsdUVTexture")
        if name in ("mix", "ifgreater", "ifgreatereq", "ifequal"):
            if name == "mix":
                return self.mix(value("bg", 0.0), value("fg", 0.0), value("mix", 0.0), wide)
            both = value("value1", 0.0), value("value2", 0.0)
            share = self.math("GREATER_THAN", *both) if name == "ifgreater" else (
                self.math("SUBTRACT", 1.0, self.math("LESS_THAN", *both)) if name == "ifgreatereq"
                else self.math("COMPARE", *both, 1e-5))
            return self.mix(value("in2", 0.0), value("in1", 0.0), share, wide)
        if name in MIXES:
            return self.node("ShaderNodeMix", {
                0: value("mix", 1.0), 6: value("bg", 0.0), 7: value("fg", 0.0)}, 2,
                             data_type="RGBA", blend_type=MIXES[name], clamp_factor=False)
        if name in ("burn", "dodge"):
            above, below = value("fg", 0.0), value("bg", 0.0)
            rest = self.math("SUBTRACT", 1.0, below if name == "burn" else above, wide=wide)
            full = self.math("SUBTRACT", 1.0, self.math("DIVIDE", rest, above, wide=wide),
                             wide=wide) if name == "burn" else self.math(
                                 "DIVIDE", below, rest, wide=wide)
            return self.mix(below, full, value("mix", 1.0), wide)
        if name in ("plus", "minus"):
            part = self.math("MULTIPLY", value("fg", 0.0), value("mix", 1.0), wide=wide)
            return self.math("ADD" if name == "plus" else "SUBTRACT", value("bg", 0.0), part,
                             wide=wide)
        if name == "invert":
            return self.math("SUBTRACT", value("amount", 1.0), value("in", 0.0), wide=wide)
        if name in ("noise2d", "noise3d", "fractal2d", "fractal3d"):  # the same noise as in Blender
            flat, layers = name.endswith("2d"), value("octaves", 1.0) if "fractal" in name else 1.0
            found = self.node("ShaderNodeTexNoise", {
                "Vector": value("texcoord" if flat else "position"), "Scale": 1.0,
                "Detail": self.math("SUBTRACT", layers, 1.0) if is_socket(layers) else layers - 1,
                "Roughness": value("diminish", 0.5), "Lacunarity": value("lacunarity", 2.0),
                "Distortion": 0.0}, 1 if wide else 0,
                              noise_dimensions="2D" if flat else "3D", normalize=False)
            found = self.math("MULTIPLY", found, value("amplitude", 1.0), wide=wide)
            return self.math("ADD", found, value("pivot", 0.0), wide=wide)
        if name in ("cellnoise2d", "cellnoise3d"):
            where = self.math("FLOOR", value("position" if name.endswith("3d") else "texcoord"),
                              wide=True)
            return self.node("ShaderNodeTexWhiteNoise", {"Vector": where})
        if name in ("worleynoise2d", "worleynoise3d"):
            return self.node("ShaderNodeTexVoronoi", {
                "Vector": value("position" if name.endswith("3d") else "texcoord"), "Scale": 1.0,
                "Randomness": value("jitter", 1.0)}, voronoi_dimensions=name[-2:].upper())
        if name in ("ramplr", "ramptb", "splitlr", "splittb"):
            across = name.endswith("lr")
            share = self.parts(value("texcoord"))[0 if across else 1]
            if name.startswith("split"):
                share = self.math("GREATER_THAN", share, value("center", 0.5))
            low, high = ("valuel", "valuer") if across else ("valuet", "valueb")
            return self.mix(value(low, 0.0), value(high, 0.0), share, wide, clamp=True)
        if name == "remap":
            low, first = value("inlow", 0.0), value("outlow", 0.0)
            share = self.math("DIVIDE", *(self.math("SUBTRACT", value(part, other), low, wide=wide)
                                          for part, other in (("in", 0.0), ("inhigh", 1.0))),
                              wide=wide)
            return self.mix(first, value("outhigh", 1.0), share, wide)
        if name == "clamp":
            most = self.math("MINIMUM", value("in", 0.0), value("high", 1.0), wide=wide)
            return self.math("MAXIMUM", most, value("low", 0.0), wide=wide)
        if name == "smoothstep":
            rows = [self.parts(value(setting, other)) if wide else [value(setting, other)]
                    for setting, other in (("in", 0.0), ("low", 0.0), ("high", 1.0))]
            found = [self.node("ShaderNodeMapRange", {0: part, 1: low, 2: high},
                               interpolation_type="SMOOTHSTEP") for part, low, high in zip(*rows)]
            return self.join(*found) if wide else found[0]
        if name in ("rotate2d", "rotate3d"):
            return self.node("ShaderNodeVectorRotate", {
                "Vector": value("in", 0.0), "Axis": value("axis", (0.0, 1.0, 0.0))
                if name == "rotate3d" else (0.0, 0.0, 1.0),
                "Angle": self.math("MULTIPLY", value("amount", 0.0), -math.pi / 180)})
        if name in ("dotproduct", "magnitude", "distance"):
            both = (value("in1", 0.0), value("in2", 0.0)) if name != "magnitude" else (
                value("in", 0.0),)
            how = {"dotproduct": "DOT_PRODUCT", "magnitude": "LENGTH", "distance": "DISTANCE"}[name]
            return self.node("ShaderNodeVectorMath", dict(enumerate(both)), 1, operation=how)
        if name in ("crossproduct", "normalize"):
            both = (value("in1", 0.0), value("in2", 0.0)) if name == "crossproduct" else (
                value("in", 0.0),)
            return self.node("ShaderNodeVectorMath", dict(enumerate(both)), operation=(
                "CROSS_PRODUCT" if name == "crossproduct" else "NORMALIZE"))
        if name == "luminance":
            return self.node("ShaderNodeVectorMath", {
                0: value("in", 0.0), 1: value("lumacoeffs", (0.2722287, 0.6740818, 0.0536895))}, 1,
                             operation="DOT_PRODUCT")
        if name in ("rgbtohsv", "hsvtorgb"):
            apart = self.tree.nodes.new("ShaderNodeSeparateColor" if name == "rgbtohsv" else
                                        "ShaderNodeSeparateXYZ")
            whole = self.tree.nodes.new("ShaderNodeCombineXYZ" if name == "rgbtohsv" else
                                        "ShaderNodeCombineColor")
            (apart if name == "rgbtohsv" else whole).mode = "HSV"
            self.feed(apart.inputs[0], value("in", 0.0))
            for number, part in enumerate(apart.outputs[:3]):
                around = number == 0 and name == "hsvtorgb"  # the color circle goes on past 1
                self.feed(whole.inputs[number], self.math("FRACT", part) if around else part)
            return whole.outputs[0]
        if re.fullmatch(r"combine[234]", name):
            if kind.endswith(("CF", "VF")):  # a color with something behind it
                return value("in1", 0.0)
            return self.join(*(value("in%d" % n, 0.0) for n in range(1, 1 + min(3, int(name[-1])))))
        if re.fullmatch(r"separate[234]", name):
            parts = self.parts(value("in", 0.0)) + [1.0]
            return {"out" + letter: part for letters in ("rgba", "xyzw")
                    for letter, part in zip(letters, parts)}
        if name == "extract":
            number = value("index", 0.0)
            return (self.parts(value("in", 0.0)) + [1.0])[
                int(number) if isinstance(number, float) and 0 <= number < 4 else 0]
        if name == "swizzle":
            letters, parts = str(value("channels", "") or "r"), self.parts(value("in", 0.0))
            found = [parts[LETTERS[letter]] if letter in LETTERS else float(letter != "0")
                     for letter in letters[:3]]
            return found[0] if len(found) == 1 else self.join(*found)
        if name == "bump" and self.report.facts["program"] == "Houdini":  # a height in the scene
            scale, unit = value("scale", 1.0), self.report.facts["meters_per_unit"] or 1.0
            return self.node("ShaderNodeBump", {  # as wide as a pixel, or fine lines are a blur
                "Height": value("height", 0.0), "Strength": 1.0, "Filter Width": 1.0,
                "Distance": self.math("MULTIPLY", scale, unit) if is_socket(scale) else
                as_one(scale) * unit})
        if name == "heighttonormal":  # a bump is made where it is used
            return "bump", value("in", 0.0), value("scale", 1.0)
        if name == "normalmap":
            found, scale = value("in"), value("scale", 1.0)
            if isinstance(found, tuple) and found and found[0] == "bump":
                found, scale = found[1], self.math("MULTIPLY", found[2], scale) if is_socket(
                    scale) or is_socket(found[2]) else as_one(found[2]) * as_one(scale)
                return self.node("ShaderNodeBump", {
                    "Height": found, "Strength": 1.0, "Distance": self.math(
                        "MULTIPLY", scale, self.size / 16)})
            return self.node("ShaderNodeNormalMap", {"Color": found, "Strength": scale})
        if name == "blackbody":
            return self.node("ShaderNodeBlackbody", {"Temperature": value("temperature", 5000.0)})
        if name in ("frame", "time"):
            node = self.tree.nodes.new("ShaderNodeValue")
            speed = 1.0 if name == "frame" else 1 / rate_of(bpy.context.scene)
            curve = new_curve(self.tree, 'nodes["%s"].outputs[0].default_value' % node.name, 0)
            for frame in dict.fromkeys((self.frames[0], self.frames[-1])):
                curve.keyframe_points.insert(frame, frame * speed).interpolation = "LINEAR"
            return node.outputs[0]
        graph = definition.getImplementation() if definition else None
        if graph is not None and hasattr(graph, "getNode") and graph.getNodes():
            return {output.getName(): self.inside(key, graph, output.getNodeName(), value,
                                                  output.getOutputString())
                    for output in graph.getOutputs() if output.getNodeName()}
        self.unknown.append(name)
        return next((found for found in map(value, ("in", "in1", "fg", "bg", "value", "default"))
                     if found is not None), 0.5)

    def texture(self, value, wide, space, split):
        """A texture from the file, or the plain color that it has when it is not there."""
        asset = value("file")
        path = getattr(asset, "path", asset) or ""
        image = load_texture(path, self.work) if path else None
        if image is None:
            name = self.report.picture_at(self.name) if not path else os.path.basename(path)
            self.report.picture(name, self.name)
            plain = value("default")
            return plain if plain and np.max(plain) > 0 else GRAY[:3] if wide else 0.5
        said = space("file").lower()
        if not wide or "raw" in said or "data" in said or value("sourceColorSpace") == "raw":
            image.colorspace_settings.name = "Non-Color"
        elif color_space(said)[0] == "ACEScg":
            image.colorspace_settings.name = "ACEScg"
        elif "lin" in said:
            image.colorspace_settings.name = "Linear Rec.709"
        elif "srgb" in said:
            image.colorspace_settings.name = "sRGB"
        node = self.tree.nodes.new("ShaderNodeTexImage")
        node.image = image
        node.extension = {"constant": "CLIP", "clamp": "EXTEND", "mirror": "MIRROR"}.get(
            value("uaddressmode"), "REPEAT")
        where = value("texcoord") if not split else value("st")
        if is_socket(where):
            self.tree.links.new(where, node.inputs["Vector"])
        if split:
            parts = self.parts(node.outputs["Color"])
            return {"rgb": node.outputs["Color"], "r": parts[0], "g": parts[1], "b": parts[2],
                    "a": node.outputs["Alpha"]}
        return node.outputs["Color"] if wide else self.parts(node.outputs["Color"])[0]

    def tidy(self):
        """Take away nodes that lead nowhere, and put the others in columns."""
        nodes, links = self.tree.nodes, self.tree.links
        while True:
            loose = [node for node in nodes if node.outputs and node.type != "OUTPUT_MATERIAL"
                     and not any(output.is_linked for output in node.outputs)]
            if not loose:
                break
            for node in loose:
                nodes.remove(node)
        above = {}
        for link in links:
            above.setdefault(link.to_node, []).append(link.from_node)
        columns, now = {}, [node for node in nodes if not node.outputs]
        for column in range(200):
            for node in now:
                columns[node] = column
            now = list(dict.fromkeys(other for node in now for other in above.get(node, ())))
        heights = {}
        for node, column in columns.items():
            node.location = -260 * column, -heights.get(column, 0)
            heights[column] = heights.get(column, 0) + 200 + 22 * len(node.inputs)


def as_one(value):
    return sum(value) / len(value) if hasattr(value, "__len__") else value


def load_texture(path, work):
    """A picture on the disk or inside a .usdz file, also when it comes in tiles."""
    from pxr import Ar
    if Ar.IsPackageRelativePath(path):
        asset = Ar.GetResolver().OpenAsset(Ar.ResolvedPath(path))
        path = os.path.join(work, "%d-%s" % (len(os.listdir(work)), os.path.basename(
            Ar.SplitPackageRelativePathInner(path)[1])))
        if asset:
            with open(path, "wb") as out:
                out.write(bytes(asset.GetBuffer()))
            image = bpy.data.images.load(path)
            image.pack()  # this folder goes away
            return image
    if "<UDIM>" in path:
        folder, name = os.path.split(path)
        shape = re.compile(r"(1\d{3})".join(map(re.escape, name.split("<UDIM>"))))
        tiles = sorted(int(found[1]) for found in map(shape.fullmatch, os.listdir(folder)) if found)
        if not tiles:
            return None
        image = bpy.data.images.load(path.replace("<UDIM>", str(tiles[0])))
        image.source, image.filepath = "TILED", path
        image.tiles[0].number = tiles[0]
        for number in tiles[1:]:
            image.tiles.new(number)
        return image
    return bpy.data.images.load(path, check_existing=True) if os.path.isfile(path) else None


def is_direct(entry, depth=0):
    """Whether the preview form holds a setting as it is: one value, or one plain texture."""
    from pxr import UsdShade
    for found in entry.GetConnectedSources()[0] if entry and depth < 12 else ():
        source, name = found.source, found.sourceName
        if found.sourceType == UsdShade.AttributeType.Input:
            return is_direct(source.GetInput(name), depth + 1)
        if source.GetPrim().IsA(UsdShade.NodeGraph):
            return is_direct(source.GetOutput(name), depth + 1)
        kind = str(UsdShade.Shader(source.GetPrim()).GetIdAttr().Get())
        if kind.startswith("ND_normalmap"):
            return source.GetInput("scale").Get() in (None, 1) and is_direct(
                source.GetInput("in"), depth + 1)
        if kind.startswith("ND_image_"):
            where = source.GetInput("texcoord")
            return not where or all("ND_texcoord" in str(UsdShade.Shader(
                one.source.GetPrim()).GetIdAttr().Get()) for one in where.GetConnectedSources()[0])
        return kind.startswith("ND_constant")
    return True


def weave(stage, made, woven, report, work, frames, moving):
    """Give the materials in Blender the patterns that the preview form does not have."""
    from pxr import UsdShade
    for place, (surface, settings) in woven.items():
        surface = UsdShade.Shader(stage.GetPrimAtPath(surface))
        for material in made.get(place, ()):
            shader = shader_of(material) if isinstance(material, bpy.types.Material) else None
            if shader is None:
                continue
            size = max([max(owner.dimensions) for owner in bpy.data.objects if any(
                slot.material == material for slot in owner.material_slots)] or [1.0])
            pattern = Pattern(material, report, work, frames, size, moving)
            try:
                for setting, weight, socket in settings:
                    found = pattern.read(surface.GetInput(setting))
                    much = pattern.read(surface.GetInput(weight)) if weight else None
                    if socket == "Emission Color":
                        pattern.feed(shader.inputs["Emission Strength"],
                                     1.0 if much is None else much)
                    elif much is not None and much != 1.0:
                        found = pattern.math("MULTIPLY", found, much, wide=True)
                    if found is not None and not isinstance(found, str):
                        pattern.feed(shader.inputs[socket], found)
                pattern.tidy()
            except Exception:  # the plain color stays, and the report says so
                traceback.print_exc()
                pattern.unknown.append("pattern")
            if pattern.unknown:
                report.say("lost", "a part of the pattern of %s, with a plain color in its place"
                           % short(material.name))


def usd_lights(stage, made, frames, report):
    """Light in USD is the brightness of the surface of a lamp. Give Blender the same, with the
    lamp at its real size."""
    from pxr import Usd, UsdGeom, UsdLux
    gone = []
    for prim in Usd.PrimRange.Stage(stage, Usd.TraverseInstanceProxies()):
        kind = str(prim.GetTypeName())
        if not kind.endswith("Light") or kind.startswith("DomeLight"):
            continue

        def attribute(name):
            """Files from before 2021 have no `inputs:` in front."""
            for full in ("inputs:" + name, name):
                found = prim.GetAttribute(full)
                if found and found.HasAuthoredValue():
                    return found
            return prim.GetAttribute("inputs:" + name)

        def value(name, otherwise, frame):
            found = attribute(name)
            result = found.Get(frame) if found else None
            return otherwise if result is None else result

        owner = next((block for place in (prim.GetPath(), prim.GetPath().GetParentPath())
                      for block in made.get(str(place), ())  # Blender can join it with its place
                      if isinstance(block, bpy.types.Object) and block.type == "LIGHT"), None)
        if owner is None:
            if UsdGeom.Imageable(prim).ComputeVisibility() != "invisible":
                gone.append(prim.GetName())
            continue
        first = frames[0]
        cone = float(value("shaping:cone:angle", 180.0, first))
        light = owner.data
        if kind == "SphereLight" and cone < 90 and light.type != "SPOT":
            light.type = "SPOT"
            light = bpy.data.lights[light.name]
        sizes = [abs(side) for side in owner.matrix_world.to_scale()]
        size = sum(sizes) / 3
        varying = [name for name in ("intensity", "exposure", "color", "colorTemperature",
                                     "enableColorTemperature")
                   if attribute(name) and attribute(name).ValueMightBeTimeVarying()]
        flat, place = light.type == "AREA", UsdGeom.Imageable(prim)

        def surface(frame):
            """The size of a flat lamp at one moment, beside that of the first."""
            sides = place.ComputeLocalToWorldTransform(frame)
            return usd_area(kind, value, frame) * (
                sides.GetRow3(0).GetLength() * sides.GetRow3(1).GetLength())

        def state(frame):
            """Color and strength at one moment."""
            color = [float(part) for part in value("color", (1, 1, 1), frame)]
            if value("enableColorTemperature", False, frame):
                warm = UsdLux.BlackbodyTemperatureAsRgb(
                    float(value("colorTemperature", 6500.0, frame)))
                color = [part * w for part, w in zip(color, warm)]
            bright = float(value("intensity", 50000.0 if kind == "DistantLight" else 1.0, frame))
            bright *= 2.0 ** float(value("exposure", 0.0, frame))
            shared = bool(value("normalize", False, frame))
            if kind == "DistantLight":
                half = math.radians(float(value("angle", 0.53, frame))) / 2
                around = math.pi * math.sin(half) ** 2
                strength = bright if shared or not around else bright * around
            else:
                area = usd_area(kind, value, frame)
                strength = math.pi * (bright / area if shared and area else bright)
            top = max(color) or 1.0
            return [part / top for part in color], strength * top

        if kind == "SphereLight":
            radius = float(value("radius", 0.5, first)) * size
            if light.type == "SPOT":
                light.spot_size = math.radians(min(180.0, max(1.0, 2 * cone)))
                light.spot_blend = min(1.0, max(0.0, float(
                    value("shaping:cone:softness", 0.0, first))))
            light.shadow_soft_size = radius
        shares = kind == "DistantLight"
        was = light.energy, getattr(light, "exposure", 0.0), getattr(light, "normalize", True)
        if hasattr(light, "exposure"):
            light.exposure = 0.0
        if hasattr(light, "normalize"):  # for a flat lamp too, as EEVEE looks at the light of the
            light.normalize = shares or flat  # whole lamp to say how far it reaches
        if not shares and (flat or not hasattr(light, "normalize")):
            shares = None  # and an older Blender knows nothing else
        around = [surface(frame) for frame in frames] if flat else [1.0]
        grows = max(around) - min(around) > 1e-6 * max(around) and min(around) > 0
        states = [state(frame) for frame in (frames if varying or grows else [first])]
        strengths = [strength for _, strength in states]
        if shares is None:
            whole = 4 * math.pi * light.shadow_soft_size ** 2 if kind == "SphereLight" else (
                usd_area(kind, value, first) * size ** 2)
            if flat:
                long = light.size_y if light.shape in ("RECTANGLE", "ELLIPSE") else light.size
                whole = light.size * long * sizes[0] * sizes[1] * (
                    math.pi / 4 if light.shape in ("DISK", "ELLIPSE") else 1)
            strengths = [strength * whole for strength in strengths]
            if grows:
                strengths = [strength * now / around[0] for strength, now in zip(
                    strengths, around)]
        if report.facts["program"] == "Blender":  # it has its own way to write a lamp
            light.exposure, light.normalize = was[1:]
            strengths = [was[0] * strength / (strengths[0] or 1) for strength in strengths]
        if len(states) > 1:
            animate(light, "color", frames, [color for color, _ in states])
            animate(light, "energy", frames, strengths)
        else:
            light.color, light.energy = states[0][0], strengths[0]
    if gone:
        report.say("lost", "%s (%s)" % (count(len(gone), "light"), names(gone)))


def usd_sky(stage, domes, frames):
    """How the sky stands and how bright it is on every frame. Blender reads that once, so the file
    gets the first of them."""
    from pxr import Gf, UsdGeom
    if not domes:
        return None
    dome, turns, power = domes[0], [], []
    for frame in frames:
        place = UsdGeom.Xformable(dome).ComputeLocalToWorldTransform(frame)
        turns.append(Matrix([row[:3] for row in place][:3]).transposed().normalized())
        shine = [dome.GetAttribute("inputs:" + name).Get(frame) for name in (
            "intensity", "exposure")]
        power.append((1.0 if shine[0] is None else shine[0]) * 2 ** (shine[1] or 0.0))
    still = all(max(abs(a - b) for one, two in zip(turn, turns[0]) for a, b in zip(one, two)) < 1e-6
                for turn in turns)
    if not still:
        first = UsdGeom.Xformable(dome).ComputeLocalToWorldTransform(frames[0])
        place = UsdGeom.Xformable(dome)
        place.ClearXformOpOrder()
        for name in dome.GetAuthoredPropertyNames():
            if name.startswith("xformOp:"):
                dome.RemoveProperty(name)
        place.AddTransformOp().Set(Gf.Matrix4d(first))
        place.SetResetXformStack(True)
    for name in ("intensity", "exposure"):  # Blender only reads the first of these two
        if dome.GetAttribute("inputs:" + name).HasAuthoredValue():
            dome.GetAttribute("inputs:" + name).Clear()
    dome.GetAttribute("inputs:intensity").Set(power[0])
    if not dome.GetAttribute("inputs:color").HasAuthoredValue():  # Blender makes that dark gray
        dome.GetAttribute("inputs:color").Set(Gf.Vec3f(1))
    return (None if still else turns), (power if max(power) > min(power) and power[0] else None)


def turn_sky(scene, stage, turning, frames):
    """Let the sky turn and fade as it does in the file."""
    from pxr import UsdGeom
    tree = scene.world.node_tree if scene.world else None
    turns, power = turning or (None, None)
    for node in tree.nodes if tree else ():
        if node.bl_idname == "ShaderNodeMapping" and turns:
            side = Matrix(((1, 0, 0), (0, 0, 1), (0, -1, 0))) if (
                UsdGeom.GetStageUpAxis(stage) == "Y") else Matrix.Identity(3)
            entry, found = node.inputs["Rotation"], []
            start = Euler(entry.default_value).to_matrix() @ side.transposed() @ turns[0]
            for turn in turns:
                now = start @ turn.transposed() @ side
                found.append(now.to_euler("XYZ", found[-1]) if found else now.to_euler("XYZ"))
            animate(tree, None, frames, [list(one) for one in found], entry=entry)
        elif node.bl_idname == "ShaderNodeBackground" and power:
            entry = node.inputs["Strength"]
            first = entry.default_value
            animate(tree, None, frames, [first * one / power[0] for one in power], entry=entry)


def usd_area(kind, value, frame):
    """The surface of a lamp, in the units of the file."""
    if kind == "RectLight":
        return float(value("width", 1.0, frame)) * float(value("height", 1.0, frame))
    radius = float(value("radius", 0.5, frame))
    if kind == "DiskLight":
        return math.pi * radius ** 2
    if kind == "CylinderLight":
        return 2 * math.pi * radius * float(value("length", 1.0, frame))
    return 4 * math.pi * radius ** 2


# glTF --------------------------------------------------------------------------------------


def read_gltf(path):
    """The description in a glTF file, and what stands behind it in a .glb."""
    with open(path, "rb") as f:
        head = f.read(12)
        try:
            if head[:4] == b"glTF":
                length, kind = struct.unpack("<I4s", f.read(8))
                if kind != b"JSON":
                    raise ValueError
                text, rest = f.read(length), f.tell()
            else:
                f.seek(0)
                text, rest = f.read(), None
            data = json.loads(text.decode("utf-8-sig"))
            version = str(data["asset"]["version"])
        except (ValueError, KeyError, TypeError, struct.error, RecursionError):
            raise Refuse("the glTF file is damaged, so export it again")
    if not version.startswith("2"):
        raise Refuse("save this file again as glTF 2.0, then use that file")
    return data, rest


def gltf_is_whole(data, path, rest):
    """Whether the file is as long as it says. Blender waits forever for a list that is cut."""
    wide = {5120: 1, 5121: 1, 5122: 2, 5123: 2, 5125: 4, 5126: 4}
    parts = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT2": 4, "MAT3": 9, "MAT4": 16}
    try:
        sizes = []
        for number, buffer in enumerate(data.get("buffers", ())):
            uri = buffer.get("uri")
            if uri is None:
                size = os.path.getsize(path) - rest if rest and number == 0 else None
            elif uri.startswith("data:"):
                size = len(uri) * 3 // 4
            else:
                size = os.path.getsize(os.path.join(os.path.dirname(path),
                                                    urllib.parse.unquote(uri)))
            sizes.append(size)
        views = data.get("bufferViews", ())
        for accessor in data.get("accessors", ()):
            number = accessor["count"]
            if not 0 < number < 2 ** 28:
                return False
            if "bufferView" not in accessor:
                continue
            view = views[accessor["bufferView"]]
            one = wide[accessor["componentType"]] * parts[accessor["type"]]
            end = view.get("byteOffset", 0) + accessor.get("byteOffset", 0) + (
                number - 1) * (view.get("byteStride") or one) + one
            size = sizes[view["buffer"]]
            if size is not None and end > size:
                return False
        above, fine, nodes = {}, {None}, data.get("nodes", ())
        for number, node in enumerate(nodes):
            for child in node.get("children", ()):
                if above.setdefault(child, number) != number or not 0 <= child < len(nodes):
                    return False  # a part hangs on one other part
        for number in list(above):
            way = set()
            while number not in fine:
                if number in way:
                    return False  # it hangs on itself
                way.add(number)
                number = above.get(number)
            fine |= way
        return True
    except (KeyError, IndexError, TypeError, AttributeError, OSError):
        return False


def gltf_rate(data):
    """Frames per second of the movement. glTF only has seconds, so count the keys in one."""
    rates = {}
    for animation in data.get("animations", ()):
        for sampler in animation.get("samplers", ()):
            try:
                times = data["accessors"][sampler["input"]]
                length = times["max"][0] - times["min"][0]
                rate = (times["count"] - 1) / length
            except (KeyError, IndexError, TypeError, ZeroDivisionError):
                continue
            if times["count"] > 4 and 10 <= rate <= 125 and abs(rate - round(rate)) < 0.02:
                rates[round(rate)] = rates.get(round(rate), 0) + times["count"]
    return max(rates, key=lambda rate: (rates[rate], -rate)) if rates else 24


def first_movement(data, wanted):
    """Put the animation that was asked for in front, because Blender plays the first one."""
    listed = data.get("animations") or []
    for number, animation in enumerate(listed):
        animation["name"] = str(animation.get("name") or "animation %d" % (number + 1))
    chosen = [animation for animation in listed if same_name(wanted, animation["name"])]
    if not chosen:
        raise no_animation(wanted, [animation["name"] for animation in listed])
    data["animations"] = chosen[:1] + [other for other in listed if other is not chosen[0]]
    return True


def join_movements(data):
    """Some programs give every thing a movement of its own, and those belong together. Two that
    move the same thing are a choice: then the first counts. Returns whether some were joined."""
    listed = data.get("animations") or ()

    def moved(animation):
        return {json.dumps(channel.get("target"), sort_keys=True)
                for channel in animation.get("channels", ())}

    if len(listed) < 2:
        return False
    first, rest = listed[0], []
    taken = moved(first)
    for other in listed[1:]:
        if moved(other) & taken:
            rest.append(other)
            continue
        taken |= moved(other)
        first["channels"] += [dict(channel, sampler=channel["sampler"] + len(first["samplers"]))
                              for channel in other["channels"]]
        first["samplers"] += other["samplers"]
    data["animations"] = [first] + rest
    return len(rest) < len(listed) - 1


def gltf_list(data, path, rest, number):
    """The numbers of one list in a glTF file, with a row for each entry."""
    accessor = data["accessors"][number]
    kind = np.dtype({5120: "i1", 5121: "u1", 5122: "<i2", 5123: "<u2", 5125: "<u4", 5126: "<f4"}[
        accessor["componentType"]])
    parts = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}[accessor["type"]]
    view = data["bufferViews"][accessor["bufferView"]]
    step = view.get("byteStride") or parts * kind.itemsize
    start = view.get("byteOffset", 0) + accessor.get("byteOffset", 0)
    size = step * (accessor["count"] - 1) + parts * kind.itemsize
    uri = data["buffers"][view["buffer"]].get("uri")
    if uri and uri.startswith("data:"):
        held = base64.b64decode(uri.split(",", 1)[1])[start:start + size]
    else:
        source = path if uri is None else os.path.join(os.path.dirname(path),
                                                       urllib.parse.unquote(uri))
        with open(source, "rb") as f:
            f.seek(start + (rest + 8 if uri is None else 0))
            held = f.read(size)
    found = np.ndarray((accessor["count"], parts), kind, held, 0, (step, kind.itemsize))
    most = np.iinfo(kind).max if accessor.get("normalized") and kind.kind in "iu" else 1
    return np.maximum(found.astype(float) / most, -1 if most > 1 else -np.inf)


def gltf_fill(data, path, rest, rate):
    """Blender goes from key to key in its own way: it leaves out how a curve bends, and a large
    turn goes fast in its middle. So a movement with few keys gets one on every frame, where the
    file says that it is. Returns whether there was any."""
    made, blob, room = {}, bytearray(), MAX_KEYS
    views, lists, changes = [], [], []

    def keep(values, kind):
        views.append({"buffer": len(data["buffers"]), "byteOffset": len(blob),
                      "byteLength": values.size * 4})
        lists.append({"bufferView": len(data["bufferViews"]) + len(views) - 1, "type": kind,
                      "componentType": 5126, "count": values.size // {
                          "SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}[kind]})
        if kind == "SCALAR":
            lists[-1].update(min=[float(values.min())], max=[float(values.max())])
        blob.extend(values.astype("<f4").tobytes())
        return len(data["accessors"]) + len(lists) - 1

    for animation in data.get("animations") or ():
        for channel in animation["channels"]:
            sampler = animation["samplers"][channel["sampler"]]
            bends = sampler.get("interpolation") == "CUBICSPLINE"
            turns = channel["target"].get("path") == "rotation"
            if not bends and not (turns and sampler.get("interpolation", "LINEAR") == "LINEAR"):
                continue
            said = sampler["input"], sampler["output"], turns
            if said not in made:
                made[said] = None
                times = gltf_list(data, path, rest, said[0])[:, 0].astype(np.float32).astype(float)
                values = gltf_list(data, path, rest, said[1])
                values = values.reshape(len(times), 3 if bends else 1, -1)
                whole = np.ceil(times[1:] * rate - 0.01) - np.floor(times[:-1] * rate + 0.01) > 1
                points = values[:, 1 if bends else 0]
                if turns and not bends:  # up to 20 degrees there is nothing to see of it
                    near = np.abs((points[1:] * points[:-1]).sum(axis=1))
                    whole &= near < math.cos(math.radians(10))
                if not whole.any() or not (np.diff(times) > 0).all() or (
                        np.ptp(times) * rate > MAX_FRAMES):
                    continue
                first, last = math.ceil(times[0] * rate), math.floor(times[-1] * rate)
                at = np.arange(first, last + 1) / rate
                near = np.abs(at - times[np.searchsorted((times[1:] + times[:-1]) / 2, at)])
                at = np.sort(np.concatenate([times, at[near > 1e-3 / rate]]))
                room -= at.size * points.shape[1]
                if room < 0:
                    continue
                n = np.clip(np.searchsorted(times, at, "right") - 1, 0, len(times) - 2)
                wide = (times[n + 1] - times[n])[:, None]
                x = (at - times[n])[:, None] / wide
                start, stop = points[n], points[n + 1]
                if bends:
                    now = ((2 * x ** 3 - 3 * x ** 2 + 1) * start + (3 * x ** 2 - 2 * x ** 3) * stop
                           + (x ** 3 - 2 * x ** 2 + x) * wide * values[n, 2]
                           + (x ** 3 - x ** 2) * wide * values[n + 1, 0])
                else:
                    near = (start * stop).sum(axis=1, keepdims=True)
                    stop, near = np.where(near < 0, -stop, stop), np.minimum(np.abs(near), 1)
                    angle = np.maximum(np.arccos(near), 1e-6)
                    now = (np.sin((1 - x) * angle) * start + np.sin(x * angle) * stop) / (
                        np.sin(angle))
                if turns:
                    now /= np.maximum(np.linalg.norm(now, axis=1, keepdims=True), 1e-9)
                made[said] = {"interpolation": "LINEAR", "input": keep(at, "SCALAR"), "output":
                              keep(now, data["accessors"][said[1]]["type"])}
            if made[said]:
                changes.append((animation, channel, made[said]))
    for animation, channel, sampler in changes:  # all of it, or nothing when something is wrong
        animation["samplers"].append(dict(sampler))
        channel["sampler"] = len(animation["samplers"]) - 1
    if changes:
        data["bufferViews"] += views
        data["accessors"] += lists
        data["buffers"].append({"byteLength": len(blob), "uri": (
            "data:application/octet-stream;base64," + base64.b64encode(blob).decode())})
    return bool(changes)


def mend_gltf(path, work):
    """A copy as .glb without the mistakes that stop Blender: a way to go from key to key that
    does not exist, and skin that hangs on a bone that is not there."""
    data, rest = read_gltf(path)
    blobs = []
    for buffer in data.get("buffers", ()):
        uri = buffer.get("uri")
        if uri is None:
            with open(path, "rb") as f:
                f.seek(rest)
                size = struct.unpack("<I4x", f.read(8))[0]
                blobs.append(f.read(size))
        elif uri.startswith("data:"):
            blobs.append(base64.b64decode(uri.split(",", 1)[1]))
        else:
            with open(os.path.join(os.path.dirname(path), urllib.parse.unquote(uri)), "rb") as f:
                blobs.append(f.read())
    whole, starts = bytearray(), []
    for blob in blobs:
        starts.append(len(whole))
        whole += blob + b"\0" * (-len(blob) % 4)
    for view in data.get("bufferViews", ()):
        view["byteOffset"] = view.get("byteOffset", 0) + starts[view.get("buffer", 0)]
        view["buffer"] = 0
    data["buffers"] = [{"byteLength": len(whole)}]
    for animation in data.get("animations", ()):
        for sampler in animation.get("samplers", ()):
            if sampler.get("interpolation") not in ("LINEAR", "STEP", "CUBICSPLINE"):
                sampler.pop("interpolation", None)
    for node in data.get("nodes", ()):
        if "skin" not in node or "mesh" not in node:
            continue
        bones = len(data["skins"][node["skin"]]["joints"])
        for part in data["meshes"][node["mesh"]]["primitives"]:
            for name, number in part["attributes"].items():
                if name.startswith("JOINTS_"):
                    accessor = data["accessors"][number]
                    view = data["bufferViews"][accessor["bufferView"]]
                    kind = np.dtype("u1" if accessor["componentType"] == 5121 else "<u2")
                    step = view.get("byteStride") or 4 * kind.itemsize
                    start = view["byteOffset"] + accessor.get("byteOffset", 0)
                    joints = np.ndarray((accessor["count"], 4), kind, whole, start,
                                        (step, kind.itemsize))
                    joints[joints >= bones] = 0
    copy = os.path.join(work, "mended.glb")
    text = json.dumps(data).encode()
    text += b" " * (-len(text) % 4)
    with open(copy, "wb") as out:
        out.write(struct.pack("<4sIII4s", b"glTF", 2, 28 + len(text) + len(whole), len(text),
                              b"JSON") + text + struct.pack("<I4s", len(whole), b"BIN\0"))
        out.write(whole)
    return copy


def gltf_hidden(data, report):
    """Take out what the file hides, which Blender shows. Returns whether there was any."""
    nodes, mark = data.get("nodes") or (), "KHR_node_visibility"
    shows = {channel["target"]["extensions"]["KHR_animation_pointer"]["pointer"]
             for animation in data.get("animations") or () for channel in animation["channels"]
             if channel["target"].get("path") == "pointer"}
    if any(mark in pointer for pointer in shows):
        report.say("lost", "the moments when parts come and go, with all of them in view")
    hidden = [number for number, node in enumerate(nodes) if (node.get("extensions") or {}).get(
        mark, {}).get("visible") is False and "/nodes/%d/extensions/%s/visible" % (
            number, mark) not in shows]
    seen = set()
    while hidden:
        number = hidden.pop()
        if number not in seen:
            seen.add(number)
            hidden += nodes[number].get("children") or ()
            for part in ("mesh", "skin", "camera"):
                nodes[number].pop(part, None)
            (nodes[number].get("extensions") or {}).pop("KHR_lights_punctual", None)
    return bool(seen)


def import_gltf(path, folder, work, report, scene):
    data, rest = read_gltf(path)
    program, version = program_in(str(data["asset"].get("generator", "")))
    if data["asset"].get("generator") == "":  # the one program that leaves its name out
        program = "Cinema 4D"
    report.facts.update(program=program, program_version=version, up="Y", meters_per_unit=1.0)
    try:
        changed = bool(report.wanted) and first_movement(data, report.wanted)
        changed = join_movements(data) or changed
        changed = gltf_hidden(data, report) or changed
    except (KeyError, IndexError, TypeError, AttributeError):
        raise Refuse("the glTF file is damaged, so export it again")
    for part, kind in (("buffers", "buffer"), ("images", "image")):
        for number, item in enumerate(data.get(part, ())):
            uri = item.get("uri") if isinstance(item, dict) else None
            if not isinstance(uri, str) or uri.startswith("data:"):
                continue
            name = urllib.parse.unquote(uri)
            found = folder.find(name, os.path.dirname(path))
            plain = re.split(r"[\\/]", name)[-1]
            report.file(kind, found or plain, bool(found))
            if not found and kind == "buffer":
                raise Refuse("put %s %s, or save the scene as .glb" % (
                    short(plain), "beside this file" if folder.open else
                    "and this glTF file together in one .zip"))
            item["uri"] = urllib.parse.quote(found) if found else "missing/%d.png" % number
            if not found:
                item.setdefault("name", plain)
            changed = True
    rate = gltf_rate(data)
    if gltf_is_whole(data, path, rest):
        try:
            changed = gltf_fill(data, path, rest, rate) or changed
        except (KeyError, IndexError, TypeError, AttributeError, ValueError, OSError):
            pass  # Blender says what is wrong with it
    if changed:
        copy = os.path.join(work, "scene" + (".glb" if rest else ".gltf"))
        text = json.dumps(data).encode()
        with open(copy, "wb") as out, open(path, "rb") as source:
            if rest:
                text += b" " * (-len(text) % 4)
                source.seek(rest)
                behind = os.path.getsize(path) - rest
                out.write(struct.pack("<4sIII4s", b"glTF", 2, 20 + len(text) + behind, len(text),
                                      b"JSON") + text)
                shutil.copyfileobj(source, out)
            else:
                out.write(text)
        path = copy
    if not data.get("meshes"):
        raise Refuse(NO_SHAPE, "no_shapes")
    if not gltf_is_whole(data, path, rest):
        raise Refuse("the glTF file is damaged, so export it again")
    needs = data.get("extensionsRequired") or ()
    if "KHR_texture_basisu" in needs and bpy.app.version < (5, 3):
        raise Refuse("save this file again with PNG or JPEG textures, then use that file")
    how = {"disable_bone_shape": True, "import_pack_images": True,
           "import_select_created_objects": False}
    set_rate(scene, rate)
    try:
        call(bpy.ops.import_scene.gltf, filepath=path, **how)
    except Refuse:  # mend the mistakes that some programs make, and try once more
        bpy.ops.wm.read_factory_settings(use_empty=True)
        scene = bpy.context.scene
        scene.name = "Scene"
        settings(scene)
        set_rate(scene, rate)
        call(bpy.ops.import_scene.gltf, filepath=mend_gltf(path, work), **how)
    if program == "Cinema 4D":
        for material in bpy.data.materials:
            as_light(material)
            shader = shader_of(material)
            if shader and shader.inputs["Base Color"].is_linked and (
                    shader.inputs["Metallic"].default_value == 1
                    and shader.inputs["Roughness"].default_value == 1):
                shader.inputs["Metallic"].default_value = 0  # it was no metal
    for material in bpy.data.materials:  # a glow that starts from black
        shader = shader_of(material)
        glow = shader.inputs["Emission Color"].path_from_id("default_value") if shader else ""
        if any(curve.data_path == glow for curve in (
                curves_of(material.node_tree) if shader else ())) and not (
                    shader.inputs["Emission Strength"].default_value):
            shader.inputs["Emission Strength"].default_value = 1.0
    for camera in data.get("cameras", ()):
        shape = camera.get("perspective", {}).get("aspectRatio")
        if shape and camera.get("name"):
            report.sizes[camera["name"]] = shape, 1.0
    titles = [str(animation.get("name") or "animation %d" % (n + 1))
              for n, animation in enumerate(data.get("animations", ()))]
    if len(titles) > 1:
        report.say("notes", "the file has %d animations (%s); this one is %s" % (
            len(titles), names(titles, 8), short(titles[0])))
    return None


# Alembic -----------------------------------------------------------------------------------


def read_ogawa(path):
    """The notes in an Alembic file, and its clocks: (samples, seconds for one round, moments)."""
    top = 1 << 63
    with open(path, "rb") as f:
        def number(place):
            f.seek(place)
            return struct.unpack("<Q", f.read(8))[0]

        def block(place):
            place &= ~top
            if not place:
                return b""
            size = number(place)
            return f.read(min(size, 1 << 24))

        try:
            start = number(8)
            children = min(number(start), 16)
            places = struct.unpack("<%dQ" % children, f.read(8 * children))
            notes = block(places[3]).decode("utf-8", "replace")
            clocks, data, place = [], block(places[4]), 0
            while place + 16 <= len(data):
                most, step, moments = struct.unpack_from("<IdI", data, place)
                place += 16
                clocks.append((most, step, struct.unpack_from("<%dd" % moments, data, place)))
                place += 8 * moments
        except (struct.error, IndexError, OSError, MemoryError):
            raise Refuse("the Alembic file is damaged or cut short, so export it again")
    return dict(re.findall(r"([\w.]+)=([^;]*)", notes)), clocks


def alembic_rate(notes, clocks):
    said = notes.get("_ai_DCC_FPS") or notes.get("FramesPerTimeUnit")
    if said and re.fullmatch(r"\d+(\.\d+)?", said) and 1 <= float(said) <= 240:
        return float(said)
    rates = []
    for most, step, moments in clocks:
        if most > 1 and 0 < step < 1:
            rates.append((most, 1 / step))
        elif most > 1 and len(moments) > 1:
            rates.append((most, 1 / max(1e-3, float(np.median(np.diff(moments))))))
    rate = max(rates)[1] if rates else 24.0
    for known in (24, 25, 30, 48, 50, 60, 24 / 1.001, 30 / 1.001, 60 / 1.001):
        if abs(rate - known) < 0.002:
            return known
    return rate if 1 <= rate <= 240 else 24.0


def import_alembic(path, folder, work, report, scene):
    notes, clocks = read_ogawa(path)
    program, version = program_in(notes.get("_ai_Application", ""))
    # Alembic has no units. These programs count in centimeters.
    meters = 0.01 if program in ("Maya", "Cinema 4D", "Unreal Engine") else 1.0
    report.facts.update(program=program, program_version=version, up="Y", meters_per_unit=meters)
    set_rate(scene, alembic_rate(notes, clocks))
    scene.frame_start = scene.frame_end = 1
    call(bpy.ops.wm.alembic_import, filepath=path, scale=meters, set_frame_range=True,
         validate_meshes=True)
    moves = any(most > 1 for most, _, _ in clocks)
    return (scene.frame_start, scene.frame_end) if moves else None


# OBJ, PLY and STL --------------------------------------------------------------------------


def import_mesh(path, folder, work, report, scene, kind):
    with open(path, "rb") as f:
        head = f.read(4000)
        program, version = program_in(head.decode("latin-1"))
    if kind == ".ply" and any(int(number) > os.path.getsize(path) for number in re.findall(
            rb"element\s+\w+\s+(\d+)", head)):
        raise Refuse("the PLY file is damaged, so save it again")
    report.facts.update(program=program, program_version=version, up="Z", meters_per_unit=1.0)
    if kind == ".ply":
        call(bpy.ops.wm.ply_import, filepath=path)
    elif kind == ".stl":
        call(bpy.ops.wm.stl_import, filepath=path)
    else:
        report.facts["up"] = "Y"
        call(bpy.ops.wm.obj_import, filepath=prepare_obj(path, folder, work, report),
             validate_meshes=True)
    return None


MAP_LINE = re.compile(
    r"^(\s*(?:map_\w+|bump|disp|decal|refl|norm)\s+)((?:-(?:blendu|blendv|cc|clamp|imfchan|texres|"
    r"boost|type|bm)\s+\S+\s+|-mm\s+\S+\s+\S+\s+|-[ost]\s+(?:-?[\d.]+(?:e-?\d+)?\s+){1,3})*)(.+)$",
    re.IGNORECASE)


def prepare_obj(path, folder, work, report):
    """A copy whose materials and pictures come from the folder of the file only."""
    copy, base = os.path.join(work, "scene.obj"), os.path.dirname(path)
    libraries = []
    with open(path, "rb") as source, open(copy, "wb") as out:
        for line in source:
            if line.lstrip()[:6].lower() == b"mtllib":
                libraries.append(line.split(None, 1)[1].decode("utf-8", "replace").strip()
                                 if len(line.split(None, 1)) > 1 else "")
                line = b"mtllib scene.mtl\n" if len(libraries) == 1 else b"\n"
            out.write(line)
    with open(os.path.join(work, "scene.mtl"), "w", encoding="utf-8") as out:
        for name in filter(None, libraries):
            found = folder.find(name, base)
            report.file("material library", found or name, bool(found))
            if not found:
                continue
            with open(found, encoding="utf-8", errors="replace") as source:
                for line in source:
                    match = MAP_LINE.match(line.rstrip("\r\n"))
                    if match:
                        picture = folder.find(match[3], os.path.dirname(found))
                        report.file("image", picture or match[3], bool(picture))
                        if not picture:
                            continue
                        line = "%s%s%s\n" % (match[1], match[2], picture)
                    out.write(line)
    return copy


# Movement ----------------------------------------------------------------------------------


def bake_caches(scene, frames, report):
    """Movement of a USD or Alembic file stays in that file, and Blender reads it on every frame.
    Give each object keyframes and shape keys of its own, and let the file go."""
    movers = {owner: [] for owner in things(scene)
              if any(c.type == "TRANSFORM_CACHE" for c in owner.constraints)}
    shapes = [Shape(owner) for owner in things(scene)
              if any(m.type == "MESH_SEQUENCE_CACHE" for m in owner.modifiers)]
    if not movers and not shapes:
        return
    points = sum(shape.size for shape in shapes) * 12 * len(frames)
    step = max(1, math.ceil(points / MAX_BAKE))
    if step > 1:
        report.say("notes", "the shapes are very detailed, so their form is stored for every %s "
                   "frame, with a smooth change in between" % ("second" if step == 2 else
                                                               "%dth" % step))
    for number, frame in enumerate(frames):
        scene.frame_set(frame)
        graph = bpy.context.evaluated_depsgraph_get()
        for owner, places in movers.items():
            now = owner.evaluated_get(graph)
            above = now.parent.matrix_world @ now.matrix_parent_inverse if now.parent else None
            if above is None:
                places.append(now.matrix_world.copy())
            elif abs(above.to_3x3().determinant()) > 1e-30:
                places.append(above.inverted() @ now.matrix_world)
            else:  # everything above it has no size, so nobody sees where it is
                places.append(places[-1] if places else Matrix())
        if number % step == 0 or number == len(frames) - 1:
            for shape in shapes:
                shape.look(frame, graph)
    loose = [shape for shape in shapes if not shape.steady]
    for shape in loose:
        bake_geometry(shape.owner, frames)
    for owner, places in movers.items():
        for constraint in [c for c in owner.constraints if c.type == "TRANSFORM_CACHE"]:
            owner.constraints.remove(constraint)
        place_keys(owner, frames, places)
    for shape in shapes:
        for modifier in [m for m in shape.owner.modifiers if m.type == "MESH_SEQUENCE_CACHE"]:
            shape.owner.modifiers.remove(modifier)
        if shape.steady:
            shape.keep()
    if bpy.data.cache_files:
        bpy.data.batch_remove(list(bpy.data.cache_files))
    scene.frame_set(frames[0])


def all_curves():
    for action in bpy.data.actions:
        for layer in action.layers:
            for strip in layer.strips:
                for bag in strip.channelbags:
                    yield from bag.fcurves


def stretch(curve, places=1.0, values=1.0, later=0.0):
    """Move the keys of a curve in time, or multiply what they say."""
    points = curve.keyframe_points
    for part in ("co", "handle_left", "handle_right"):
        found = np.empty(len(points) * 2, np.float32)
        points.foreach_get(part, found)
        points.foreach_set(part, (found.reshape(-1, 2) * [places, values] + [later, 0]).ravel())
    curve.update()


def start_later(span, report):
    """Blender films from frame 0 on. A film that starts earlier moves to there as a whole."""
    first = span[0] if span else math.floor((moving_span() or (0, 0))[0] + 1e-3)
    if first >= 0:
        return span
    for curve in all_curves():
        stretch(curve, later=-first)
    for cache in bpy.data.cache_files:
        cache.frame_offset -= first
    for volume in bpy.data.volumes:
        volume.frame_start -= first
    for data in bpy.data.lights:
        if "qr_frames" in data:
            data["qr_frames"] = [frame - first for frame in data["qr_frames"]]
    report.say("notes", "frame %d of the file is frame 0 of the film" % first)
    return (0, span[1] - first) if span else None


def place_keys(owner, frames, places):
    """Keyframes for place, turn and size, from one matrix for each frame."""
    parts = [place.decompose() for place in places]
    turns = near_turns([part[1] for part in parts])
    owner.rotation_mode = "QUATERNION"
    skewed = any(max(abs(a - b) for row, other in zip(place, Matrix.LocRotScale(*part))
                     for a, b in zip(row, other)) > 1e-3 * max(1e-9, max(map(abs, part[2])))
                 for place, part in zip(places, parts))
    if skewed:
        skew_keys(owner, frames, places)
        return
    animate(owner, "location", frames, [part[0] for part in parts])
    animate(owner, "rotation_quaternion", frames, turns)
    animate(owner, "scale", frames, [part[2] for part in parts])


def skew_keys(owner, frames, places):
    """A leaning box has no place, turn and size of its own. Two objects together do: one turns
    and stretches, and the other turns first."""
    helper = bpy.data.objects.new(owner.name + " skew", None)
    for collection in owner.users_collection:
        collection.objects.link(helper)
    helper.parent, helper.matrix_parent_inverse = owner.parent, owner.matrix_parent_inverse.copy()
    helper.rotation_mode = "QUATERNION"
    owner.parent, owner.matrix_parent_inverse = helper, Matrix()
    outer, inner = [], []
    for place in places:
        left, sizes, right = np.linalg.svd(np.array(place.to_3x3()))
        if np.linalg.det(left) < 0:
            left, sizes = left * [1, 1, -1], sizes * [1, 1, -1]
        if np.linalg.det(right) < 0:
            right, sizes = right * [[1], [1], [-1]], sizes * [1, 1, -1]
        outer.append((place.translation.copy(), Matrix(left.tolist()).to_quaternion(), sizes))
        inner.append(Matrix(right.tolist()).to_quaternion())
    animate(helper, "location", frames, [part[0] for part in outer])
    animate(helper, "rotation_quaternion", frames, [part[1] for part in outer])
    animate(helper, "scale", frames, [part[2] for part in outer])
    owner.location, owner.scale = (0, 0, 0), (1, 1, 1)
    animate(owner, "rotation_quaternion", frames, inner)


class Shape:
    """The form of one object, frame by frame."""

    def __init__(self, owner):
        self.owner, self.keys, self.used, self.frames, self.dress = owner, [], [], [], None
        self.steady = owner.type == "MESH"  # the same points on every frame, in the same faces
        self.size = len(owner.data.vertices) if self.steady else 0
        for modifier in owner.modifiers:
            if self.steady and modifier.type != "MESH_SEQUENCE_CACHE":
                modifier.show_viewport = False  # only for now: keep() turns it on again

    def look(self, frame, graph):
        if not self.steady:
            return
        mesh = self.owner.evaluated_get(graph).data
        points = np.empty(len(mesh.vertices) * 3, np.float32)
        mesh.vertices.foreach_get("co", points)
        corners = np.empty(len(mesh.loops), np.int32)
        mesh.loops.foreach_get("vertex_index", corners)
        dress = [corners]  # and its colors, and where its textures lie
        for layer in mesh.attributes:
            wide, name = {"FLOAT2": (2, "vector"), "FLOAT_COLOR": (4, "color"),
                          "BYTE_COLOR": (4, "color")}.get(layer.data_type, (0, ""))
            if wide:
                dress.append(np.empty(len(layer.data) * wide, np.float32))
                layer.data.foreach_get(name, dress[-1])
        self.dress = self.dress or dress
        if (len(points) != self.size * 3 or len(corners) != len(self.owner.data.loops)
                or len(dress) != len(self.dress)
                or not all(map(np.array_equal, dress, self.dress))):
            self.steady, self.keys = False, []
            return
        if not self.keys or not np.array_equal(points, self.keys[-1]):
            self.keys.append(points)
        self.used.append(len(self.keys) - 1)
        self.frames.append(frame)

    def keep(self):
        """Put the forms in the object: one is its own form, and more are shape keys."""
        owner = self.owner
        for modifier in owner.modifiers:
            modifier.show_viewport = True
        if owner.data.users > 1:
            owner.data = owner.data.copy()
        if owner.data.shape_keys:
            owner.shape_key_clear()
        mesh = owner.data
        normals = follow_shape(mesh) if len(self.keys) > 1 else None
        mesh.vertices.foreach_set("co", self.keys[0])
        mesh.update()
        if normals is not None:
            mesh.normals_split_custom_set(normals)
        if len(self.keys) == 1:
            return
        first = {key: frame for key, frame in reversed(list(zip(self.used, self.frames)))}
        for number, points in enumerate(self.keys):
            block = owner.shape_key_add(name="frame %d" % first[number], from_mix=False)
            block.points.foreach_set("co", points)
            block.interpolation = "KEY_LINEAR"
        keys = mesh.shape_keys
        keys.use_relative = False
        places = [block.frame for block in keys.key_blocks]
        animate(keys, "eval_time", self.frames, [places[key] for key in self.used])


def keep_clouds(scene, frames):
    """Store the files of each cloud in the scene itself."""
    for owner in things(scene, "VOLUME"):
        data = owner.data
        if not data.is_sequence:  # it stands still: take it on a frame where it is in view
            hides = [curve for curve in curves_of(owner) if curve.data_path == "hide_viewport"]
            scene.frame_set(next((frame for frame in frames if not any(
                curve.evaluate(frame) > 0.5 for curve in hides)), frames[0]))
        bake_geometry(owner, frames if data.is_sequence else frames[:1])
        data.is_sequence, data.filepath = False, ""
    scene.frame_set(frames[0])


def follow_shape(mesh):
    """Normals that are fixed in space stay behind when a shape bends. Returns them, so that they
    can be set again in the form that bends along."""
    fixed = mesh.attributes.get("custom_normal")
    if fixed is None or fixed.data_type != "FLOAT_VECTOR":
        return None
    normals = [corner.vector[:] for corner in mesh.corner_normals]
    mesh.attributes.remove(fixed)
    return normals


def bake_geometry(owner, frames):
    """Keep a form whose points come and go, like a splash of water, in a packed bake."""
    group = bpy.data.node_groups.new("Movement of " + owner.name, "GeometryNodeTree")
    for way in ("INPUT", "OUTPUT"):
        group.interface.new_socket("Geometry", in_out=way, socket_type="NodeSocketGeometry")
    start, bake, end = (group.nodes.new(kind) for kind in (
        "NodeGroupInput", "GeometryNodeBake", "NodeGroupOutput"))
    if not len(bake.bake_items):
        bake.bake_items.new("GEOMETRY", "Geometry")
    group.links.new(start.outputs[0], bake.inputs[0])
    group.links.new(bake.outputs[0], end.inputs[0])
    start.location, end.location = (-200, 0), (400, 0)
    if owner.type != "MESH" and any(slot.material for slot in owner.material_slots):
        paint = group.nodes.new("GeometryNodeSetMaterial")  # points and hair can forget theirs
        paint.inputs["Material"].default_value = owner.material_slots[0].material
        paint.location = (200, 0)
        group.links.new(bake.outputs[0], paint.inputs["Geometry"])
        group.links.new(paint.outputs[0], end.inputs[0])
    modifier = owner.modifiers.new("Movement", "NODES")
    modifier.node_group = group
    place = max((n for n, m in enumerate(owner.modifiers) if m.type == "MESH_SEQUENCE_CACHE"),
                default=-1)
    owner.modifiers.move(len(owner.modifiers) - 1, place + 1)
    settings = modifier.bakes[0]
    settings.bake_mode = "ANIMATION" if len(frames) > 1 else "STILL"
    settings.bake_target = "PACKED"
    settings.use_custom_simulation_frame_range = True
    settings.frame_start, settings.frame_end = frames[0], frames[-1]
    helper = bpy.data.objects.new("Bake", None)  # Blender asks for a chosen object in plain sight
    bpy.context.scene.collection.objects.link(helper)
    bpy.context.view_layer.objects.active = helper
    bpy.ops.object.geometry_node_bake_single(
        session_uid=owner.session_uid, modifier_name=modifier.name, bake_id=settings.bake_id)
    bpy.data.objects.remove(helper)
    for other in owner.modifiers:
        other.show_viewport = True


def free_forms():
    """Blender stops the weight of a form at 0 and 1, and programs also go past that."""
    for keys in bpy.data.shape_keys:
        for curve in curves_of(keys) if keys.use_relative else ():
            found = re.fullmatch(r'key_blocks\["(.*)"\]\.value', curve.data_path)
            block = keys.key_blocks.get(bpy.utils.unescape_identifier(found[1])) if found else None
            if block and len(curve.keyframe_points):
                values = np.empty(len(curve.keyframe_points) * 2, np.float32)
                curve.keyframe_points.foreach_get("co", values)
                block.slider_min = max(-10, min(block.slider_min, float(values[1::2].min())))
                block.slider_max = min(10, max(block.slider_max, float(values[1::2].max())))


def moving_span():
    """First and last frame with a keyframe on something that the scene uses."""
    first, last = math.inf, -math.inf
    for blocks in (bpy.data.objects, bpy.data.cameras, bpy.data.lights, bpy.data.shape_keys,
                   bpy.data.materials, bpy.data.node_groups, bpy.data.worlds,
                   [tree for _, tree in trees()]):
        for block in blocks:
            for curve in curves_of(block):
                points = curve.keyframe_points
                if len(points) < 2:
                    continue
                values = np.empty(len(points) * 2, np.float32)
                points.foreach_get("co", values)
                if np.ptp(values[1::2]) > 1e-6:
                    first, last = min(first, values[0]), max(last, values[-2])
    return (first, last) if first < last else None


# Materials ---------------------------------------------------------------------------------

GRAY = (0.6, 0.6, 0.6, 1.0)


def trees():
    """Every node tree in the scene, with the data-block that holds it."""
    for block in (*bpy.data.materials, *bpy.data.worlds, *bpy.data.lights):
        if block.node_tree:
            yield block, block.node_tree
    for group in bpy.data.node_groups:
        yield group, group


def shader_of(material):
    """The main shader of a material."""
    nodes = material.node_tree.nodes if material.node_tree else ()
    return next((node for node in nodes if node.bl_idname == "ShaderNodeBsdfPrincipled"), None)


def tiles_used(image):
    """The numbers of the tiles that the shapes with this picture reach: 1001, 1002 and so on."""
    holders = {owner for owner, tree in trees() if any(
        getattr(node, "image", None) == image for node in tree.nodes)}
    found = set()
    for mesh in {owner.data for owner in bpy.data.objects if owner.type == "MESH" and any(
            slot.material in holders for slot in owner.material_slots)}:
        layer = mesh.uv_layers.active
        if layer and len(layer.uv):
            places = np.empty(len(layer.uv) * 2, np.float32)
            layer.uv.foreach_get("vector", places)
            corners = np.nan_to_num(places).reshape(-1, len(layer.uv[0].vector))
            ends = np.array([face.loop_total for face in mesh.polygons]).cumsum()[:-1]
            middle = np.floor([part.mean(0) for part in np.split(corners, ends)]).astype(int)
            found |= {1001 + int(u) + 10 * int(v) for u, v in np.unique(middle, axis=0)
                      if 0 <= u < 10 and 0 <= v < 900}
    return found


def whole_tiles(image, folder, work, report):
    """A texture can be cut in tiles that lie next to each other. Some files name only the first
    one. A tile that is not there gets a plain gray one in its place."""
    path = bpy.path.abspath(image.filepath)
    name = os.path.basename(path)
    if image.source == "FILE":
        found = re.fullmatch(r"(.*[._])1\d{3}(\.\w+)", name)
        if not found or not folder.holds(path) or not os.path.isfile(path):
            return
        name = "<UDIM>".join(found.groups())
    elif "<UDIM>" not in name:
        return
    place, shape = os.path.dirname(path), re.compile(
        r"(1\d{3})".join(map(re.escape, name.split("<UDIM>"))))
    here = {int(found[1]): found[0] for found in map(shape.fullmatch, os.listdir(place)) if found}
    used = tiles_used(image)
    if image.source == "FILE" and (len(here) < 2 or not used - {1001} or not used & set(here)):
        return
    gone = sorted(used - set(here))[:200]
    if gone:
        new = tempfile.mkdtemp(prefix="tiles-", dir=work)
        for tile in here.values():
            shutil.copyfile(os.path.join(place, tile), os.path.join(new, tile))
        plain = bpy.data.images.new("plain", 8, 8)
        plain.pixels = [0.8, 0.8, 0.8, 1.0] * 64
        plain.file_format = "PNG"
        for number in gone:
            plain.filepath_raw = os.path.join(new, name.replace("<UDIM>", str(number)))
            plain.save()
        bpy.data.images.remove(plain)
        place = new
        report.say("lost", "%s of texture %s, with plain gray in %s place" % (
            count(len(gone), "tile"), short(name), "its" if len(gone) == 1 else "their"))
    image.source, image.filepath = "TILED", os.path.join(place, name)
    numbers = sorted({*here, *gone})
    image.tiles[0].number = numbers[0]
    for number in numbers[1:]:
        if image.tiles.get(number) is None:
            image.tiles.new(number)
    image.pack()


def pack_pictures(folder, work, report):
    """Put every picture inside the .blend, and take out those that are not there. Blender shows
    a missing picture in bright pink."""
    gone = {}
    for image in list(bpy.data.images):
        if image.source not in ("FILE", "TILED") or image.type in ("RENDER_RESULT", "COMPOSITING"):
            continue
        inside = image.packed_file is not None or len(image.packed_files) > 0
        if not inside or image.source == "TILED":
            whole_tiles(image, folder, work, report)
        inside = image.packed_file is not None or len(image.packed_files) > 0
        path = bpy.path.abspath(image.filepath)
        if not inside:
            outer = path.split("[")[0] if ".usdz[" in path else path
            here = not image.get("missing") and folder.holds(outer) or path.startswith(
                bpy.app.tempdir)
            try:
                if here:
                    image.pack()
            except RuntimeError:
                pass
            inside = image.packed_file is not None or len(image.packed_files) > 0
        if not inside or not image.size[0]:
            gone[image] = os.path.basename(path.replace("\\", "/"))
    for owner, tree in trees():
        for node in list(tree.nodes):
            if node.bl_idname not in ("ShaderNodeTexImage", "ShaderNodeTexEnvironment"):
                continue
            image = node.image
            if image is not None and image not in gone:
                continue
            used = any(link.from_node == node for link in tree.links)
            name = report.picture_at(owner.name) if image is None else image_name(image, gone)
            without_picture(tree, node)
            tree.nodes.remove(node)
            if used and (name is not None or image is not None):
                report.picture(name, owner.name if owner.id_type == "MATERIAL" else None)
    for image in gone:
        bpy.data.images.remove(image)
    for image in bpy.data.images:  # the .blend does not tell where this computer keeps its files
        if image.is_float and image.colorspace_settings.name == "sRGB":
            space = "ACEScg" if "acescg" in image.filepath.lower() else "Linear Rec.709"
            try:  # these pictures hold amounts of light, and no colors for a screen
                image.colorspace_settings.name = space
            except TypeError:
                pass
        if image.packed_file or len(image.packed_files):
            image.filepath_raw = "//" + os.path.basename(image.filepath.replace("\\", "/"))


def image_name(image, gone):
    known = image.name if not re.match(r"qr\d{4}|Image(\.\d+)?$", image.name) else ""
    return known or ("" if gone[image].startswith("qr") else gone[image])


def without_picture(tree, node):
    """Let everything that a picture went to use a plain value instead."""
    for socket in [link.to_socket for link in tree.links if link.from_node == node]:
        for link in list(socket.links):
            tree.links.remove(link)
        if socket.name.startswith("Emission") and socket.type == "RGBA":
            socket.default_value = (0, 0, 0, 1)  # it glowed in the form of the picture
            color = socket.node.inputs.get("Base Color")
            if color and not color.is_linked and max(color.default_value[:3]) < 0.02:
                color.default_value = GRAY
        elif socket.type == "RGBA" and hasattr(socket, "default_value"):
            value = tuple(socket.default_value)
            if socket.name in ("Base Color", "Color", "A", "B", "Color1", "Color2", "Image"):
                if link_is_white_or_black(value):
                    socket.default_value = GRAY
        elif socket.node.bl_idname == "ShaderNodeVectorMath":
            socket.default_value = (1, 1, 1)  # the light of the sky, times its color


def link_is_white_or_black(value):
    return max(value[:3]) < 0.02 or min(value[:3]) > 0.98


def empty_materials():
    """A material without a shader renders black. Let it count as no material."""
    empty = [material for material in bpy.data.materials if not material.node_tree or not any(
        node.bl_idname == "ShaderNodeOutputMaterial" and (
            node.inputs["Surface"].is_linked or node.inputs["Volume"].is_linked)
        for node in material.node_tree.nodes)]
    if empty:
        bpy.data.batch_remove(empty)


def plain_materials(scene, report):
    """A shape without a material gets a plain gray one, or the colors in its points."""
    plain, painted, gray, colored = None, {}, 0, report.colored
    for owner in things(scene, "MESH", "CURVE", "CURVES", "SURFACE", "META", "FONT", "POINTCLOUD"):
        slots = [slot.material for slot in owner.material_slots]
        colors = getattr(owner.data, "color_attributes", None)
        if any(slots):
            continue
        if colors and len(colors):
            colored += 1
            name = colors[max(0, getattr(colors, "render_color_index", 0))].name
            material = painted.get(name) or new_material("Colors " + name, name)
            painted[name] = material
        else:
            plain = plain or new_material("Plain")
            material, gray = plain, gray + 1
        if len(owner.material_slots):
            for slot in owner.material_slots:
                slot.material = material
        else:
            owner.data.materials.append(material)
    if gray:
        report.say("added", "a gray material for %s" % count(gray, "shape"))
    if colored:
        report.say("added", "a material in the color of %s" % count(colored, "shape"))


def new_material(name, colors=None):
    material = bpy.data.materials.new(name)
    if not material.node_tree:
        material.use_nodes = True
    shader = shader_of(material)
    shader.inputs["Base Color"].default_value = GRAY
    shader.inputs["Roughness"].default_value = 0.45
    if colors:
        node = material.node_tree.nodes.new("ShaderNodeAttribute")  # also for hair and points
        node.attribute_name = colors
        node.location = (-300, 200)
        material.node_tree.links.new(node.outputs["Color"], shader.inputs["Base Color"])
    return material


# Camera and light --------------------------------------------------------------------------

SHAPES = ("MESH", "CURVE", "CURVES", "SURFACE", "META", "FONT", "POINTCLOUD", "VOLUME")


# Every way out of the middle of a box: to its sides, its edges and its corners.
AROUND = np.array([(x, y, z) for x in (-1, 0, 1) for y in (-1, 0, 1) for z in (-1, 0, 1)
                   if x or y or z], np.float32)


def some_frames(frames, most=24):
    """A few frames, spread over the film, with the first and the last."""
    if len(frames) <= most:
        return list(frames)
    return sorted({frames[round(n * (len(frames) - 1) / (most - 1))] for n in range(most)})


def points_of(scene, frames):
    """{object: its points in the world}, for each frame. A few points say enough."""
    graph = bpy.context.evaluated_depsgraph_get()
    moments = []
    for frame in frames:
        scene.frame_set(frame)
        graph = bpy.context.evaluated_depsgraph_get()
        found, number = {}, 0
        for instance in graph.object_instances:
            owner = instance.object
            if owner.type not in SHAPES or not instance.show_self or owner.hide_render:
                continue
            number += 1
            if number > 20000:
                break
            place = np.array(instance.matrix_world)
            points = None
            if owner.type == "MESH" and not instance.is_instance and len(owner.data.vertices):
                mesh = owner.data
                points = np.empty(len(mesh.vertices) * 3, np.float32)
                mesh.vertices.foreach_get("co", points)
                points = points.reshape(-1, 3)
                sides = points / np.maximum(np.ptp(points, axis=0), 1e-9)
                points = np.concatenate([points[::max(1, len(points) // 400)],
                                         points[(sides @ AROUND.T).argmax(0)]])
            elif any(any(corner) for corner in owner.bound_box):
                points = np.array([corner[:] for corner in owner.bound_box])
            if points is None:
                continue
            points = points @ place[:3, :3].T + place[:3, 3]
            points = points[np.isfinite(points).all(1)]
            if len(points):
                name = (instance.parent if instance.is_instance else owner).original.name
                found[name] = np.concatenate([found[name], points]) if name in found else points
        moments.append(found)
    return moments


def size_of(points):
    return float(np.linalg.norm(np.ptp(points, axis=0))) if len(points) else 0.0


def key_moments(scene, frames):
    """The frames to look at, and the points of the scene at each: a few, spread over the film, and
    those where something reaches farthest. A hand that goes up fast is at its highest between two
    of the few. How many frames that takes is counted and not timed, so that a file gives the same
    camera on every computer."""
    few = some_frames(frames)
    seen = dict(zip(few, points_of(scene, few)))
    heavy = max(sum(map(len, found.values())) for found in seen.values()) or 1
    corners = sum(len(thing.data.vertices) for thing in scene.objects if thing.type == "MESH")
    most = min(240, 2_000_000 // heavy, 20_000_000 // max(1, corners))
    between = [frame for frame in some_frames(frames, max(24, most)) if frame not in seen]
    if not between:
        return few, list(seen.values())
    seen.update(zip(between, points_of(scene, between)))
    about, far = subject([seen[frame] for frame in few]), {}
    for frame in sorted(seen):
        points = [points for name, points in seen[frame].items() if name in about]
        if not points:
            continue
        points = np.concatenate(points)
        middle = (points.min(0) + points.max(0)) / 2
        for start in (0, 1):  # in the scene, and from the middle of the model at that moment
            for way, reach in enumerate(((points - middle * start) @ AROUND.T).max(0)):
                if reach > far.get((start, way), (-math.inf, 0))[0]:
                    far[start, way] = float(reach), frame
    chosen = sorted({*few, *(frame for _, frame in far.values())})
    return chosen, [seen[frame] for frame in chosen]


def surrounds(outer, inner):
    """Whether a big thing is only a floor or a sky for the rest."""
    low, high = outer.min(0), outer.max(0)
    sides = np.maximum(high - low, 1e-9)
    if sides[2] < 0.08 * sides[:2].min():
        return True
    around = (inner.min(0) >= low - 0.05 * sides).all() and (inner.max(0) <= high + 0.05 *
                                                             sides).all()
    shell = np.abs((outer - (low + high) / 2) / (sides / 2)).max(axis=1)
    return bool(around and shell.min() > 0.55)


def subject(moments):
    """The names of the things that a film is about: all of them, without a sky or a floor that is
    far bigger than everything on it."""
    whole = {}
    for found in moments:
        for name, points in found.items():
            whole.setdefault(name, []).append(points)
    whole = {name: np.concatenate(parts) for name, parts in whole.items()}
    left = sorted(whole, key=lambda name: size_of(whole[name]), reverse=True)

    def detail(names):
        return sum(len(getattr(bpy.data.objects[name].data, "vertices", ())) for name in names
                   if name in bpy.data.objects)

    while len(left) > 1:
        rest = np.concatenate([whole[name] for name in left[1:]])
        times = size_of(whole[left[0]]) / (size_of(rest) or 1e9)
        data = getattr(bpy.data.objects.get(left[0]), "data", None)
        plain = 0 < len(getattr(data, "polygons", ())) <= 4  # one plane is a floor or a backdrop
        if (times < (1.8 if plain else 3) or not surrounds(whole[left[0]], rest)
                or times < 30 and detail(left[:1]) > 2 * detail(left[1:])):  # it is the model
            break
        left.pop(0)
    return set(left)


def look_at(place, target):
    return (Vector(target) - Vector(place)).to_track_quat("-Z", "Y")


def front_of(scene, names):
    """The way that a figure looks: from its heels to its toes. Without feet it is the front of the
    scene."""
    way = Vector()
    scene.frame_set(scene.frame_start)
    for rig in things(scene, "ARMATURE"):
        if not any(child.name in names for child in rig.children_recursive) and not any(
                modifier.type == "ARMATURE" and modifier.object == rig for name in names
                for modifier in getattr(scene.objects.get(name), "modifiers", ())):
            continue
        for bone in rig.pose.bones:
            if bone.parent and re.search(r"(toe|legdigit)(?!.*(nub|end|ik|ctrl|roll))|^ball_[lr]$",
                                         bone.name, re.I):
                step = rig.matrix_world.to_3x3() @ (bone.head - bone.parent.head)
                step.z = 0
                if step.length > 1e-9:
                    way += step.normalized()
    return math.atan2(way.y, way.x) if way.length > 0.5 else -math.pi / 2


def together(found, about, start):
    """The points of the model at one moment, without the few pieces that flew far away."""
    parts = [points for name, points in found.items() if name in about]
    if not parts:
        return np.zeros((1, 3))
    points = np.concatenate(parts)
    if len(parts) < 10 or start is None or size_of(points) < 1.5 * size_of(start):
        return points
    middles = np.array([(part.min(0) + part.max(0)) / 2 for part in parts])
    low, high = np.percentile(middles, [6, 94], axis=0)
    air = (high - low) * 0.1
    near = ((middles >= low - air) & (middles <= high + air)).all(1)
    return np.concatenate([part for part, close in zip(parts, near) if close]) if any(near) else (
        points)


def add_camera(scene, moments, frames, size=None):
    """A camera that shows the whole model from the front, a little from the side and from above,
    during the whole film of this SIZE. When the model travels far, the camera travels along."""
    if size:
        scene.render.resolution_x, scene.render.resolution_y = size
    about = subject(moments)
    each = [together(moments[0], about, None)]
    each += [together(found, about, each[0]) for found in moments[1:]]
    middles = np.array([(points.min(0) + points.max(0)) / 2 for points in each])
    few = some_frames(range(frames[0], frames[-1] + 1))
    even = [n for n, frame in enumerate(frames) if frame in few]
    whole = np.concatenate(each)
    own = max(size_of(points) for points in each) or 1.0
    travels = len(frames) > 1 and size_of(whole) > 2.2 * own
    camera = bpy.data.objects.new("Added camera", bpy.data.cameras.new("Added camera"))
    scene.collection.objects.link(camera)
    camera.data.lens = 50
    side, up = front_of(scene, about) + math.radians(28), math.radians(14)
    toward = Vector((math.cos(side) * math.cos(up), math.sin(side) * math.cos(up), math.sin(up)))
    camera.rotation_mode = "QUATERNION"
    camera.rotation_quaternion = look_at(toward, (0, 0, 0))
    if travels:
        smooth = middles[even]
        for _ in range(3):  # follow the way, and not every step
            padded = np.concatenate([smooth[:1], smooth, smooth[-1:]])
            smooth = (padded[:-2] + padded[1:-1] * 2 + padded[2:]) / 4
        smooth[:, 2] = middles[:, 2].mean() if np.ptp(middles[:, 2]) < own else smooth[:, 2]
        path = [frames[n] for n in even]
        way = np.stack([np.interp(frames, path, smooth[:, n]) for n in range(3)], axis=1)
    points = np.concatenate([p - m for p, m in zip(each, way)]) if travels else whole
    middle = (points.min(0) + points.max(0)) / 2
    points = (points - middle) * 1.12 + middle  # air around it
    scene.camera = camera
    bpy.context.view_layer.update()
    place, _ = camera.camera_fit_coords(bpy.context.evaluated_depsgraph_get(),
                                        points.astype(float).ravel().tolist())
    place = np.array(place)
    if own <= 1e-9 or not np.isfinite(place).all():
        place = middle + np.array(toward) * 3
    if travels:
        animate(camera, "location", path, smooth + place)
    else:
        camera.location = place
    far = np.linalg.norm(place - middle)
    camera.data.clip_start = max(1e-4, (far - own) / 100 if far > own else own / 1000)
    camera.data.clip_end = far + 100 * own
    return camera


def view_of(scene, camera, moments):
    """What a camera shows at its best moment, both from 0 to 1: how much of the subject is in
    view, and how much of the picture that fills."""
    best = 0.0, 0.0
    about = subject(moments)
    for found in moments_with_frames(scene, moments):
        points = [p for name, p in found.items() if name in about]
        if not points:
            continue
        points = np.concatenate(points)
        graph = bpy.context.evaluated_depsgraph_get()
        eye = camera.evaluated_get(graph)
        render = scene.render
        matrix = np.array(eye.calc_matrix_camera(
            graph, x=render.resolution_x, y=render.resolution_y) @ eye.matrix_world.inverted())
        flat = np.c_[points, np.ones(len(points))] @ matrix.T
        front = flat[:, 3] > 0
        if eye.data.type == "ORTHO":
            front = np.ones(len(flat), bool)
        inside = front & (np.abs(flat[:, 0]) <= np.abs(flat[:, 3])) & (
            np.abs(flat[:, 1]) <= np.abs(flat[:, 3]))
        if inside.any():
            fills = np.ptp(flat[inside, :2] / np.abs(flat[inside, 3:]), axis=0).max() / 2
            best = max(best, (float(inside.mean()), float(fills)))
    return best


def meets(scene, camera, moments):
    """Whether a camera has something in front of it. A wall can fill the picture with all of its
    corners outside."""
    spots = [(n + 0.5) / 8 for n in range(8)]
    for found in moments_with_frames(scene, moments):
        graph = bpy.context.evaluated_depsgraph_get()
        eye = camera.evaluated_get(graph)
        origin, ahead = eye.matrix_world.translation, -eye.matrix_world.col[2].to_3d()
        _, right, low, top = (eye.matrix_world @ corner for corner in
                              eye.data.view_frame(scene=scene))
        boxes = [(points.min(0), points.max(0)) for name, points in found.items()
                 if getattr(scene.objects.get(name), "type", "") != "MESH"]  # smoke, for one
        for spot in (low + (right - low) * x + (top - low) * y for x in spots for y in spots):
            start, way = (spot, ahead) if eye.data.type == "ORTHO" else (origin, spot - origin)
            if scene.ray_cast(graph, start, way.normalized())[0]:
                return True
            with np.errstate(divide="ignore", invalid="ignore"):
                for here, there in boxes:
                    sides = np.array([here - start, there - start]) / np.array(way)
                    if np.nanmin(sides.max(0)) >= max(0, np.nanmax(sides.min(0))):
                        return True
    return False


def moments_with_frames(scene, moments):
    for found, frame in zip(moments, scene["qr_moments"]):
        scene.frame_set(frame)
        yield found


def whole_film(data):
    """Blender knows no film and no lens under 1 mm. With both made larger the view is the same."""
    if data.clip_start <= 0 or data.clip_end <= data.clip_start:  # a file can leave these out
        data.clip_start, data.clip_end = 0.01, 10000
    if data.sensor_height <= 0 < data.sensor_width:  # Cinema 4D: the film decides
        data.sensor_height = data.sensor_width * 9 / 16
    parts = {name: [curve for curve in curves_of(data) if curve.data_path == name]
             for name in ("lens", "sensor_width", "sensor_height")}
    least = {}
    for name, curves in parts.items():
        values = [point.co[1] for curve in curves for point in curve.keyframe_points]
        least[name] = min(values) if values else getattr(data, name)
    if min(least["sensor_width"], least["lens"]) <= 0:
        data.sensor_width, data.lens = data.sensor_width or 36, data.lens or 50
    elif min(least.values()) < 1 and data.type == "PERSP":
        grow = 36 / least["sensor_width"]
        for name, curves in parts.items():
            for curve in curves:
                stretch(curve, values=grow)
            if not curves:
                setattr(data, name, getattr(data, name) * grow)
        data.dof.aperture_fstop *= grow  # the blur stays the same too


def choose_camera(scene, wanted, moments, report):
    """The camera of the film: the one that was asked for, the one that is marked in the file, one
    that moves, or the first. Without one that shows something, there comes a new one. The views
    that a program works with count when they have the model well in view."""
    cameras = things(scene, "CAMERA")
    report.cameras = len(cameras)
    for data in {camera.data for camera in cameras}:
        whole_film(data)
    if wanted:
        chosen = next((c for c in cameras if c.name.lower() == wanted.lower()), None)
        if chosen is None and wanted.lower() == "new":
            add_camera(scene, moments, scene["qr_moments"], report.film)
            report.say("added", "a camera that shows the whole model")
            return
        if chosen is None:
            raise Refuse("there is no camera called %s; the file has %s" % (
                short(wanted), names([c.name for c in cameras], 6) or "no camera"), "no_camera")
        scene.camera = chosen
        return
    if report.filmed and scene.objects.get(report.filmed):
        scene.camera = scene.objects[report.filmed]
    standard = ("persp", "perspshape", "top", "front", "side", "back", "left", "right", "bottom",
                "producer perspective", "producer top", "producer front", "producer right",
                "editor camera", "viewport")

    def is_view(camera):
        return re.sub(r"\.\d{3}$", "", camera.name.lower()) in standard

    def moving(camera):
        above, found = camera, moves(camera.data) or len(camera.constraints) > 0
        while above is not None and not found:
            found, above = moves(above), above.parent
        return found

    def shows(camera):
        seen, fills = view_of(scene, camera, moments)
        if not is_view(camera) or moving(camera):
            return seen > 0 or meets(scene, camera, moments)
        return camera.data.type != "ORTHO" and seen > 0.7 and fills > 0.3

    if scene.camera is None or is_view(scene.camera):
        order = sorted(cameras, key=lambda camera: (
            is_view(camera), camera.data.type == "ORTHO", not moving(camera),
            cameras.index(camera)))
        scene.camera = next((camera for camera in order if shows(camera)), None)
    if scene.camera is None:
        add_camera(scene, moments, scene["qr_moments"], report.film)
        report.say("added", "a camera that shows the whole model" + (
            "" if not cameras or all(map(is_view, cameras)) else
            ", because the camera in the file looks past it" if len(cameras) == 1 else
            ", because the cameras in the file look past it"))
    elif len(cameras) > 1:
        report.say("notes", "the file has %d cameras (%s); the film looks through %s" % (
            len(cameras), names([c.name for c in cameras]), scene.camera.name))


class Subject:
    """What the film is about: its middle and size, over the whole film."""

    def __init__(self, moments):
        about = subject(moments)
        self.names = about
        self.points = np.concatenate([points for found in moments for name, points in found.items()
                                      if name in about] or [np.zeros((1, 3))])
        self.all = np.concatenate([points for found in moments for points in found.values()]
                                  or [np.zeros((1, 3))])
        self.low, self.high = self.points.min(0), self.points.max(0)
        self.middle = Vector((self.low + self.high) / 2)
        self.radius = max(size_of(self.points) / 2, 1e-5)

    def stands_on_something(self, moments):
        """Whether the file has a floor of its own under the model."""
        for name, points in ((n, p) for found in moments[:1] for n, p in found.items()):
            low, high = points.min(0), points.max(0)
            wide = (high - low)[:2].min()
            if (high - low)[2] < 0.06 * wide and wide > 0.9 * (self.high - self.low)[:2].max() and (
                    abs(high[2] - self.low[2]) < 0.2 * self.radius or name not in self.names):
                return True
        return False


def film_size(scene, moments, report):
    """The size of the film: what the file says about it, or 1920 x 1080 in the form of the camera.
    Programs write the usual film backs for every film, so those only count when a wide picture
    cuts off a part of the model."""
    camera, render = scene.camera, scene.render
    size = report.sizes.get(camera.name) or report.sizes.get(camera.data.name)
    if size and all(side == int(side) and 64 <= side <= 8192 for side in size):
        render.resolution_x, render.resolution_y = (int(side) for side in size)
        return
    wide, high = size or (camera.data.sensor_width, camera.data.sensor_height)
    if not high or camera.name == "Added camera" or abs(wide / high - 16 / 9) < 0.012:
        return
    usual = any(abs(wide / high - back) < 0.012 for back in (1.5, 1.3704, 4 / 3))
    before = view_of(scene, camera, moments)[0] if usual else 0
    shape = min(4.0, max(0.25, wide / high))
    width = min(1920 if shape >= 1 else 1080, (1080 if shape >= 1 else 1920) * shape)
    render.resolution_x, render.resolution_y = (2 * round(side / 2) for side in (width,
                                                                                width / shape))
    if usual and view_of(scene, camera, moments)[0] < before + 0.04:
        render.resolution_x, render.resolution_y = 1920, 1080


def tidy_camera(scene, about):
    """Keep what the camera shows sharp and whole, also when the file has odd settings."""
    camera = scene.camera
    place = np.array(camera.matrix_world.translation)
    far = float(np.linalg.norm(about.all - place, axis=1).max())
    near = float((about.middle - camera.matrix_world.translation).length)
    data = camera.data
    if not moves(data):
        data.clip_end = max(data.clip_end, far * 2)
        if near > about.radius:
            data.clip_start = min(data.clip_start, (near - about.radius) / 5)
        data.clip_start = max(min(data.clip_start, near / 20), 1e-5)
    focus = data.dof
    if focus.use_dof and not focus.focus_object and not (
            near / 6 < focus.focus_distance < near * 6 and focus.aperture_fstop > 0.05):
        focus.use_dof = False  # a distance that nobody set would blur everything


def moves(block):
    """Whether a data-block has keyframes."""
    return bool(block.animation_data and block.animation_data.action)


def add_studio(scene, about):
    """Soft light from three sides in a light room, sized to the model. It shows form and shine."""
    middle, radius = about.middle, about.radius
    scene.frame_set(scene.frame_start)
    eye = scene.camera.matrix_world.translation - middle
    around = math.atan2(eye.y, eye.x)
    for name, turned, height, away, wide, strength in (
            ("Key light", -52, 48, 3.2, 2.4, 1.0), ("Fill light", 62, 18, 3.6, 2.8, 0.25),
            ("Rim light", 165, 44, 3.2, 1.8, 1.0)):
        light = bpy.data.lights.new(name, "AREA")
        owner = bpy.data.objects.new(name, light)
        scene.collection.objects.link(owner)
        angle, up = around + math.radians(turned), math.radians(height)
        owner.location = middle + Vector((math.cos(angle) * math.cos(up),
                                          math.sin(angle) * math.cos(up),
                                          math.sin(up))) * radius * away
        owner.rotation_euler = look_at(owner.location, middle).to_euler()
        light.shape, light.size = "DISK", radius * wide
        light.energy = strength * 0.75 * math.pi ** 2 * (radius * away) ** 2
        owner.visible_camera = False
    scene.world = studio_world()


BACKDROP = (0.70, 0.69, 0.67)  # what the camera sees behind the model
BELOW, ABOVE = (0.16, 0.15, 0.14), (0.9, 0.92, 0.95)  # the light of the room, times ROOM
ROOM = 0.4


def studio_floor(scene, about, moments, report):
    """A floor that has the color of the backdrop where no shadow falls, so that nobody sees where
    it ends. A shadow catcher does that too, but it draws a dark line around the model."""
    middle, radius, low = about.middle, about.radius, about.low[2] - about.radius * 0.001
    eyes = []
    for frame in scene["qr_moments"]:
        scene.frame_set(frame)
        eyes.append(scene.camera.matrix_world.translation.z)
    if about.stands_on_something(moments) or min(eyes) < low:
        report.say("added", "soft light from a studio")
        return
    report.say("added", "soft light from a studio, with a shadow on the ground")
    rings = np.concatenate([[0], np.geomspace(0.05, 60, 72)]) * radius
    turns = np.arange(64) * math.pi / 32
    spots = np.array([(middle.x, middle.y, low)] + [
        (middle.x + ring * math.cos(turn), middle.y + ring * math.sin(turn), low)
        for ring in rings[1:] for turn in turns])
    faces = [(0, 1 + n, 1 + (n + 1) % 64) for n in range(64)]
    faces += [(1 + 64 * ring + n, 1 + 64 * ring + 64 + n, 1 + 64 * ring + 64 + (n + 1) % 64,
               1 + 64 * ring + (n + 1) % 64) for ring in range(len(rings) - 2) for n in range(64)]
    # All the light on the floor, as if nothing stood on it.
    room = next(node.inputs["Strength"].default_value for node in scene.world.node_tree.nodes
                if node.bl_idname == "ShaderNodeBackground" and node.name != "Backdrop")
    light = room * math.pi * (np.array(BELOW) + (np.array(ABOVE) - BELOW) * 5 / 6)
    light = light + sum(lamp_on_floor(lamp, spots) for lamp in things(scene, "LIGHT"))[:, None]
    away = np.linalg.norm(spots - spots[0], axis=1) / radius
    fade = np.clip((away - 2) / 6, 0, 1)
    fade = (1 - fade * fade * (3 - 2 * fade))[:, None]
    paint = np.minimum(np.array(BACKDROP) * math.pi / light, 0.8) * fade
    glow = np.array(BACKDROP) - paint * light / math.pi  # what the paint does not give back
    mesh = bpy.data.meshes.new("Ground")
    mesh.from_pydata(spots.tolist(), [], faces)
    for name, color in (("paint", paint), ("glow", glow)):
        layer = mesh.attributes.new(name, "FLOAT_COLOR", "POINT")
        layer.data.foreach_set("color", np.column_stack(
            [color, np.ones(len(spots))]).astype(np.float32).ravel())
    look = bpy.data.materials.new("Ground")
    if not look.node_tree:
        look.use_nodes = True
    tree = look.node_tree
    tree.nodes.clear()
    paint, glow, matte, shine, whole, plain, ray, mix, end = (
        tree.nodes.new("ShaderNode" + kind) for kind in (
            "Attribute", "Attribute", "BsdfDiffuse", "Emission", "AddShader", "BsdfDiffuse",
            "LightPath", "MixShader", "OutputMaterial"))
    paint.attribute_name, glow.attribute_name = "paint", "glow"
    for start, stop in ((paint.outputs["Color"], matte.inputs["Color"]),
                        (glow.outputs["Color"], shine.inputs["Color"]),
                        (matte.outputs[0], whole.inputs[0]), (shine.outputs[0], whole.inputs[1]),
                        (ray.outputs["Is Camera Ray"], mix.inputs[0]),
                        (plain.outputs[0], mix.inputs[1]), (whole.outputs[0], mix.inputs[2]),
                        (mix.outputs[0], end.inputs[0])):
        tree.links.new(start, stop)
    for number, node in enumerate(tree.nodes):
        node.location = (number * 200 - 900, 0)
    mesh.materials.append(look)
    scene.collection.objects.link(bpy.data.objects.new("Ground", mesh))


def lamp_on_floor(lamp, spots):
    """The light that a round lamp gives to spots on a floor."""
    place, half = np.array(lamp.matrix_world), lamp.data.size / 2
    parts = [(ring * half, turn * math.pi / 6 + ring * 7)
             for ring in (0.2, 0.45, 0.63, 0.77, 0.89, 0.98) for turn in range(12)]
    found = np.zeros(len(spots))
    for ring, turn in parts:
        part = place @ (ring * math.cos(turn), ring * math.sin(turn), 0, 1)
        way = spots - part[:3]
        far = np.linalg.norm(way, axis=1)
        found += np.maximum(-way @ place[:3, 2], 0) * np.maximum(-way[:, 2], 0) / far ** 4
    return lamp.data.energy / math.pi * found / len(parts)


def studio_world():
    """A room that is light above and darker below. The camera sees one even color."""
    world = bpy.data.worlds.new("Studio")
    if not world.node_tree:
        world.use_nodes = True
    tree = world.node_tree
    tree.nodes.clear()
    place, split, spread, ramp, light, back, ray, mix, end = (
        tree.nodes.new("ShaderNode" + kind) for kind in (
            "TexCoord", "SeparateXYZ", "MapRange", "ValToRGB", "Background", "Background",
            "LightPath", "MixShader", "OutputWorld"))
    spread.inputs["From Min"].default_value = -1
    ramp.color_ramp.elements[0].color = (*BELOW, 1)
    ramp.color_ramp.elements[1].color = (*ABOVE, 1)
    light.inputs["Strength"].default_value = ROOM
    back.name = "Backdrop"  # what the camera sees, and what gives no light
    back.inputs["Color"].default_value = (*BACKDROP, 1)
    for start, stop in ((place.outputs["Generated"], split.inputs[0]),
                        (split.outputs["Z"], spread.inputs["Value"]),
                        (spread.outputs["Result"], ramp.inputs[0]),
                        (ramp.outputs[0], light.inputs["Color"]),
                        (ray.outputs["Is Camera Ray"], mix.inputs[0]),
                        (light.outputs[0], mix.inputs[1]), (back.outputs[0], mix.inputs[2]),
                        (mix.outputs[0], end.inputs[0])):
        tree.links.new(start, stop)
    for number, node in enumerate((place, split, spread, ramp, light, back, ray, mix, end)):
        node.location = (number * 200 - 900, 0)
    return world


def real_lamps(about):
    """A lamp of FBX has a brightness and no size, and it gives the same light near and far unless
    the file says how it fades. Work out its power, and a size that fits its distance."""
    def shine(light, strength, full):
        """Give a lamp its power, or the way that its power changes. FULL is the power of 100."""
        change, frames = light.get("qr_change"), light.get("qr_frames")
        if change:
            animate(light, "energy", range(frames[0], frames[1] + 1), [
                part * full for part in change])
        else:
            light.energy = strength * full
        for name in [name for name in light.keys() if name.startswith("qr_")]:
            del light[name]

    for owner in bpy.data.objects:
        light = owner.data if owner.type == "LIGHT" else None
        if light is not None and "qr_sun" in light:
            shine(light, light["qr_sun"], math.pi)
        if light is None or "qr_flat" not in light:
            continue
        strength, fades = light["qr_flat"], light["qr_decay"]
        away = (owner.matrix_world.translation - about.middle).length or about.radius
        unit = sum(map(abs, owner.matrix_world.to_scale())) / 3 or 1.0
        if light.type == "AREA":
            light.size = 0.4 * away / unit
        else:
            light.shadow_soft_size = 0.02 * away
        reach = 1.0
        if fades in (0, 1):
            if not light.node_tree:
                light.use_nodes = True
            glow = next((node for node in light.node_tree.nodes
                         if node.bl_idname == "ShaderNodeEmission"), None)
            if glow:
                # EEVEE does not look at nodes, and every lamp in it fades with its distance. So give
                # the lamp the power that is right where the model stands, and take it off here.
                reach = max(away, 1e-3) ** (2 - fades)
                node = light.node_tree.nodes.new("ShaderNodeLightFalloff")
                node.inputs["Strength"].default_value = 1.0 / reach
                node.location = (glow.location[0] - 200, glow.location[1])
                light.node_tree.links.new(node.outputs["Linear" if fades else "Constant"],
                                          glow.inputs["Strength"])
        shine(light, strength, reach * unit ** min(fades, 2) * (
            math.pi ** 2 if light.type == "AREA" else 4 * math.pi ** 2))


# The picture -------------------------------------------------------------------------------


def test_picture(scene, work, frame, white=None):
    """A tiny picture of the shapes: (how much of them is black, how bright the light parts are).
    With WHITE every shape is a white card, and that measures the light and not the colors."""
    render, cycles, view = scene.render, scene.cycles, scene.view_layers[0]
    image, path = render.image_settings, os.path.join(work, "test.exr")
    wide = render.resolution_x / render.resolution_y
    side = max(16, round(96 * math.sqrt(wide)))
    test = ((render, {"resolution_x": side, "resolution_y": max(16, round(side / wide)),
                      "film_transparent": True, "filepath": path}),
            (cycles, {"samples": 16, "use_denoising": False, "use_adaptive_sampling": False,
                      "max_bounces": 4, "device": "CPU"}),
            (view, {"material_override": white}))
    kept = [(owner, {key: getattr(owner, key) for key in values}) for owner, values in test]
    try:
        for owner, values in test:
            for key, value in values.items():
                setattr(owner, key, value)
        image.file_format, image.color_mode, image.color_depth = "OPEN_EXR", "RGBA", "32"
        scene.frame_set(frame)
        bpy.ops.render.render(write_still=True)
        picture = bpy.data.images.load(path)
        values = np.empty(picture.size[0] * picture.size[1] * 4, np.float32)
        picture.pixels.foreach_get(values)
        bpy.data.images.remove(picture)
    finally:
        for owner, values_before in kept:
            for key, value in values_before.items():
                setattr(owner, key, value)
        image.file_format, image.color_mode, image.color_depth = "PNG", "RGBA", "8"
        if os.path.exists(path):
            os.remove(path)
    values = values.reshape(-1, 4)
    shape = values[values[:, 3] > 0.9]
    if len(shape) < 8:
        return None
    light = np.nan_to_num(shape[:, :3]).max(1)  # blue light is light too, and never looks bright
    return float((light < 0.008).mean()), float(np.percentile(light, 90))


# What the light parts of a white card get: at least, and in a picture that is lit well.
LOW_LIGHT, GOOD_LIGHT = 0.3, 0.75


def light_level(scene, work, frames, studio=False):
    """How much light falls on the model: None when the picture shows no shape. A picture that
    looks good says enough; a dark one can also be a black car, so then a white card tells."""
    moments, looks = some_frames(frames, 3), [0.0]
    if not studio:
        looks = [look[1] for look in (test_picture(scene, work, frame) for frame in moments)
                 if look is not None]
        if not looks:
            return None
        if LOW_LIGHT < max(looks) < 1.3:
            return GOOD_LIGHT
    white = new_material("White card")
    shader_of(white).inputs["Base Color"].default_value = (0.8, 0.8, 0.8, 1)
    shader_of(white).inputs["Roughness"].default_value = 1.0
    cards = [test_picture(scene, work, frame, white) for frame in moments]
    bpy.data.materials.remove(white)
    card = max((card[1] for card in cards if card), default=0.0)
    return card if card > 1e-9 else max(looks)


def turn_lamps(scene, factor):
    """Make every lamp and the room FACTOR times as bright, so that they keep their balance."""
    for light in {owner.data for owner in scene.objects if owner.type == "LIGHT"}:
        light.energy *= factor
        for curve in curves_of(light):
            if curve.data_path == "energy":
                stretch(curve, values=factor)
    tree = scene.world.node_tree if scene.world else None
    for node in tree.nodes if tree else ():
        if node.bl_idname == "ShaderNodeBackground" and not node.inputs["Strength"].is_linked:
            if node.name != "Backdrop":
                node.inputs["Strength"].default_value *= factor
                for curve in curves_of(tree):
                    if curve.data_path == node.inputs["Strength"].path_from_id("default_value"):
                        stretch(curve, values=factor)


def has_metal(scene):
    """Whether something is metal, which only shows what is around it."""
    for owner in things(scene, *SHAPES):
        for slot in owner.material_slots:
            shader = shader_of(slot.material) if slot.material else None
            if shader and (shader.inputs["Metallic"].is_linked
                           or shader.inputs["Metallic"].default_value > 0.5):
                return True
    return False


def open_shadows(scene, work, frames, report):
    """A few lamps in an empty room leave metal and shadows black. When that shows in the picture,
    let the room give a little light too. What stands behind the model stays as it was."""
    if scene.world and not glowless(scene.world):
        return
    looks = [look for look in (test_picture(scene, work, frame) for frame in some_frames(frames, 3))
             if look]
    metal = has_metal(scene)
    if not looks or max(look[0] for look in looks) < (0.05 if metal else 0.3):
        return
    scene.world = studio_world()
    for node in scene.world.node_tree.nodes:
        if node.name == "Backdrop":
            node.inputs["Color"].default_value = (0, 0, 0, 1)
    report.say("added", "a soft light room, so that metal has something to reflect" if metal else
               "a little light from the room, for the dark parts")


def set_brightness(scene, work, frames, report):
    """Each program counts light in its own way, and its camera has an exposure that no file
    keeps. Turn all lamps up or down together when the picture is far too dark or too bright.
    Returns whether there is light at all."""
    level = light_level(scene, work, frames)
    if level is None:
        return True
    if level < 1e-9:
        return False
    if not LOW_LIGHT < level < 2.0:
        turn_lamps(scene, GOOD_LIGHT / level)
        report.say("notes", "all lights are turned %s by the same amount, for a picture that is "
                   "lit well" % ("down" if level > 1 else "up"))
    return True


# All together ------------------------------------------------------------------------------


def find_file(options, work):
    """The scene, the folder that it may read from, and what kind of file it is."""
    path = os.path.abspath(options["file"])
    if not os.path.exists(path):
        raise Refuse("the file has moved, so choose it again")
    root = options.get("folder") or (path if os.path.isdir(path) else os.path.dirname(path))
    outside = bool(options.get("outside"))
    if os.path.isdir(path):
        path = pick_scene(path)
    elif kind_of(path) == "zip":
        name = os.path.splitext(os.path.basename(path))[0]
        root = os.path.join(work, "unpacked", name if name.strip(". ") else "scene")
        os.makedirs(root)
        unzip(path, root)
        path, outside = pick_scene(root), False
    folder = Folder(root, outside, options.get("textures"))
    if not folder.holds(path):
        raise Refuse("the file is outside its folder")
    kind = kind_of(path)
    if kind == "zip":
        raise Refuse("the .zip holds another .zip, so send that one")
    ending = os.path.splitext(path)[1].lower()
    if ending != kind and kind != ".gltf" and (ending, kind) not in (
            (".usd", ".usda"), (".usd", ".usdc")):  # Blender goes by the name
        path = shutil.copyfile(path, os.path.join(work, "named" + kind))
    return path, folder, kind


def film_span(span, report):
    """First and last frame: what the file says, or else where its keyframes are."""
    moving = moving_span()
    baked = any(bake.bake_mode == "ANIMATION" for owner in bpy.data.objects
                for modifier in owner.modifiers if modifier.type == "NODES"
                for bake in modifier.bakes)
    if moving is None and not baked:
        first = int(span[0]) if span else 1
        if span and span[1] > span[0]:
            report.say("notes", "the scene stands still, so the film is one frame")
        return first, first
    if span is None:
        span = math.floor(moving[0] + 1e-3), math.ceil(moving[1] - 1e-3)
    span = max(-1000000, int(span[0])), min(1048574, int(span[1]))
    if span[1] - span[0] >= MAX_FRAMES:
        raise Refuse("the film has %d frames, and %d is the most" % (
            span[1] - span[0] + 1, MAX_FRAMES), "too_big")
    return span


def convert(options, report, work):
    path, folder, kind = find_file(options, work)
    quick = bool(options.get("facts_only"))
    report.facts["format"], report.quick = KINDS[kind], quick
    report.wanted, report.film = options.get("animation"), options.get("resolution")
    if report.wanted and KINDS[kind] not in ("FBX", "glTF"):
        raise no_animation(report.wanted, ())
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.name = "Scene"
    settings(scene)
    load = {"USD": import_usd, "FBX": import_fbx, "glTF": import_gltf, "Alembic": import_alembic}
    if KINDS[kind] in load:
        span = load[KINDS[kind]](path, folder, work, report, scene)
    else:
        span = import_mesh(path, folder, work, report, scene, kind)
    scene = bpy.context.scene  # an importer may have started again
    if report.space == "ACEScg":  # who works in it chose the light and the colors in this view
        try:
            scene.view_settings.view_transform = "ACES 1.3"
        except TypeError:
            pass
    if not any(owner.type in SHAPES for owner in scene.objects):
        raise Refuse(NO_SHAPE, "no_shapes")
    free_forms()
    empty_materials()
    materials = {slot.material for owner in scene.objects for slot in owner.material_slots
                 if slot.material}
    plain_materials(scene, report)  # first, because a form that is stored keeps its material
    span = start_later(span, report)
    bpy.context.view_layer.update()
    if span:
        frames = range(int(span[0]), int(span[1]) + 1)
        if len(frames) > MAX_FRAMES:
            raise Refuse("the film has %d frames, and %d is the most" % (len(frames), MAX_FRAMES),
                         "too_big")
        bake_caches(scene, frames if not quick else some_frames(frames, 3), report)
    if not quick:
        keep_clouds(scene, frames if span else range(1, 2))
    scene.frame_start, scene.frame_end = film_span(span, report)
    frames = range(scene.frame_start, scene.frame_end + 1)
    pack_pictures(folder, work, report)
    if folder.open and not all(entry["exists"] for entry in report.files):
        report.facts["searched"] = [place for places in folder.places() for place in places]

    scene["qr_moments"], moments = key_moments(scene, frames)
    if not any(moments):
        raise Refuse("every shape in this file is hidden, so show one and export again",
                     "no_shapes")
    lamps = things(scene, "LIGHT")
    report.lamps = len(lamps)
    choose_camera(scene, options.get("camera"), moments, report)
    film_size(scene, moments, report)
    scene.frame_set(scene.frame_start)
    about = Subject(moments)
    tidy_camera(scene, about)
    real_lamps(about)
    tell(scene, about, len(materials), report)
    lit = lamps or scene.world and not glowless(scene.world)
    if lit and not quick and not set_brightness(scene, work, frames, report):
        for owner in lamps:  # they give no light at all
            bpy.data.objects.remove(owner)
        lit = False
    if lit and not quick:
        open_shadows(scene, work, frames, report)
    if not lit:
        add_studio(scene, about)
        level = None if quick else light_level(scene, work, frames, studio=True)
        if level and level > 1e-6:
            turn_lamps(scene, GOOD_LIGHT / level)
        bpy.context.view_layer.update()
        studio_floor(scene, about, moments, report)
    del scene["qr_moments"]
    scene.frame_set(scene.frame_start)
    if not quick:
        save(options["blend"])


def glowless(world):
    """Whether a room is there but gives no light."""
    nodes = world.node_tree.nodes if world.node_tree else ()
    return not any(node.bl_idname == "ShaderNodeBackground"
                   and node.inputs["Strength"].default_value > 0
                   and (node.inputs["Color"].is_linked
                        or max(node.inputs["Color"].default_value[:3]) > 0) for node in nodes)


def settings(scene):
    """Good settings for a film: clean pictures, and the colors of the materials as they are."""
    scene.render.engine = "CYCLES"
    scene.render.resolution_x, scene.render.resolution_y = 1920, 1080
    scene.render.resolution_percentage = 100
    scene.cycles.samples, scene.cycles.use_adaptive_sampling = SAMPLES, True
    scene.cycles.adaptive_threshold = 0.02
    scene.cycles.use_denoising = True
    scene.eevee.light_threshold = 1e-4  # EEVEE leaves out a weak lamp at some distance
    scene.eevee.use_raytracing = True  # without it a coat mirrors a lamp behind something else
    for view in ("Khronos PBR Neutral", "AgX", "Standard"):
        try:
            scene.view_settings.view_transform = view
            break
        except TypeError:
            continue
    image = scene.render.image_settings
    if hasattr(image, "media_type"):
        image.media_type = "IMAGE"
    image.file_format, image.color_mode, image.color_depth = "PNG", "RGBA", "8"


def tell(scene, about, materials, report):
    """Count what is in the scene."""
    shapes = [owner for owner in scene.objects if owner.type in SHAPES
              and (not owner.hide_render or moves(owner))]
    keyed = {owner.data for owner in shapes if getattr(owner.data, "shape_keys", None)
             and owner.data.shape_keys.use_relative}  # the others are movement
    whole = np.ptp(about.all, axis=0)
    report.facts.update({
        "frame_start": scene.frame_start, "frame_end": scene.frame_end,
        "fps": round(rate_of(scene), 3), "camera": scene.camera.name,
        "resolution": [scene.render.resolution_x, scene.render.resolution_y],
        "size_meters": [round(float(side), 4) for side in whole],
        "counts": {
            "meshes": len(shapes), "materials": materials,
            "images": sum(1 for image in bpy.data.images if image.source in ("FILE", "TILED")),
            "missing_images": sum(1 for f in report.files
                                  if f["kind"] == "image" and not f["exists"]),
            "cameras": report.cameras, "lights": report.lamps,
            "armatures": sum(1 for owner in scene.objects if owner.type == "ARMATURE"),
            "shape_keys": sum(len(mesh.shape_keys.key_blocks) - 1 for mesh in keyed)}})


def save(path):
    path = os.path.abspath(path)
    bpy.data.orphans_purge(do_recursive=True)
    bpy.ops.wm.save_as_mainfile(filepath=path, compress=True, copy=True,
                                relative_remap=not bpy.data.volumes)  # 5.2 finds a path in none
    if not os.path.isfile(path):
        raise Refuse("saving the scene failed: make room on the disk, then try again")


def write(path, data):
    with open(path + ".part", "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, ensure_ascii=False)
    os.replace(path + ".part", path)


def main():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    if len(argv) != 2:
        raise SystemExit("usage: blender -b --python blender_convert.py -- REPORT.json OPTIONS")
    out, options = argv
    if options.lstrip().startswith("{"):
        options = json.loads(options)
    else:
        with open(options, encoding="utf-8") as f:
            options = json.load(f)
    # When Blender itself stops halfway, this is what the report says.
    write(out, {"error": "the file is damaged, or too big for this computer",
                "code": "unreadable"})
    faulthandler.dump_traceback_later(float(options.get("seconds") or 3600), exit=True)
    began, report = time.perf_counter(), Report()
    folder = os.path.dirname(os.path.abspath(options.get("blend") or out))
    os.makedirs(folder, exist_ok=True)
    work = tempfile.mkdtemp(prefix=".convert-", dir=folder)
    try:
        convert(options, report, work)
        data = report.data()
        data["file"] = os.path.abspath(options["file"])
        if not options.get("facts_only"):
            data["scene_file"] = os.path.abspath(options["blend"])
    except Refuse as error:
        data = {"error": str(error), "code": error.code}
    except MemoryError:
        data = {"error": "the scene is too big for the memory of this computer", "code": "too_big"}
    except Exception as error:  # the report must never be silent about it
        traceback.print_exc()
        data = {"error": "the file is damaged, so save it again (%s: %s)" % (
            type(error).__name__, short(error, 120)), "code": "unreadable"}
    finally:
        shutil.rmtree(work, ignore_errors=True)
    data["seconds"] = round(time.perf_counter() - began, 2)
    write(out, data)
    faulthandler.cancel_dump_traceback_later()


if __name__ == "__main__":
    main()
