# SPDX-FileCopyrightText: 2026 Qubera
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Check, pack, time and render 3D scenes from the command line."""

import argparse
import contextlib
import difflib
import glob
import hashlib
import itertools
import json
import math
import os
import re
import struct
import sys
import tempfile
import time
import zlib

from . import __version__, apps
from .engines import (BLENDER_IDS, ENGINES, QUBERA_BLENDER, QUBERA_FRAMES, QUBERA_GB,
                      engine_for)

RESOLUTIONS = {
    "720": (1280, 720),
    "1080": (1920, 1080),
    "1440": (2560, 1440),
    "2160": (3840, 2160),
    "4k": (3840, 2160),
}
MAX_FRAMES = 100000
MAX_LINES = 10  # of a list of files that are missing
# What Blender cannot pack into a .blend file, or does not read back from there.
STAYS_OUTSIDE = ("image sequence", "movie", "movie clip", "volume", "cache", "other file")
FRAME_FILE = re.compile(r"frame_-?\d+\.(png|exr)$")
PICTURE_SIDE = 640  # pixels of the long side of each frame in the picture that check makes
PICTURE_MARK = b"Software\0qubera-render"  # in that PNG, so that check only writes over its own
PROGRAM = "qubera-render"
SCENE = "a Blender scene, or a USD, FBX, glTF, Alembic, OBJ, PLY or STL file"


# Parsing ---------------------------------------------------------------------------------


def parse_frames(spec):
    """'1-48' or '1,5,10-20' -> sorted list of frame numbers."""
    frames = set()
    for part in spec.replace(" ", "").split(","):
        if not part:
            continue
        numbers = re.fullmatch(r"(-?\d+)(?:-(-?\d+))?", part)
        if not numbers:
            raise ValueError("%s: write the frames as 1-48 or 1,5,10-20" % part)
        start, end = numbers.groups()
        if end is not None:
            start, end = int(start), int(end)
            if end < start:
                raise ValueError("frame range %s runs backwards, so write it as %d-%d" % (
                    part, end, start))
            if end - start + 1 > MAX_FRAMES:
                raise ValueError("frame range %s is longer than %d frames" % (part, MAX_FRAMES))
            frames.update(range(start, end + 1))
        else:
            frames.add(int(part))
        if len(frames) > MAX_FRAMES:
            raise ValueError("more than %d frames" % MAX_FRAMES)
    if not frames:
        raise ValueError("write the frames as 1-48 or 1,5,10-20")
    return sorted(frames)


def parse_resolution(spec):
    """'1080', '1080p', '4k' or '1280x720' -> (width, height)."""
    key = re.sub(r"(?<=\d)p$", "", spec.lower())
    if key in RESOLUTIONS:
        return RESOLUTIONS[key]
    try:
        width, height = (int(v) for v in key.split("x"))
    except ValueError:
        raise ValueError("write the resolution as 720, 1080, 1440 or 2160, or as a width and "
                         "height like 1280x720")
    if not (16 <= width <= 16384 and 16 <= height <= 16384):
        raise ValueError("resolution must be between 16 and 16384 pixels per side")
    return width, height


def number(least):
    """An argument type: a whole number of at least LEAST."""

    def parse(text):
        try:
            value = int(text)
        except ValueError:
            value = None
        if value is None or value < least:
            raise argparse.ArgumentTypeError("%r is not a number of %d or more" % (text, least))
        return value

    return parse


def spread(frames, count):
    """Pick COUNT frames spread evenly over FRAMES, always including the first."""
    if count >= len(frames):
        return list(frames)
    if count == 1:
        return [frames[len(frames) // 2]]
    step = (len(frames) - 1) / (count - 1)
    return sorted({frames[round(i * step)] for i in range(count)})


# Check -----------------------------------------------------------------------------------


def active_scene(info):
    return next(s for s in info["scenes"] if s["name"] == info["active_scene"])


def find_problems(info):
    """What stands in the way of a render, by kind."""
    scene, problems = active_scene(info), {}
    engine = engine_for(scene["engine_id"])
    if not engine.renders:
        name = "the unknown engine " + engine.name if engine.key == "unknown" else engine.name
        problems["engine"] = "the scene uses %s, so choose Cycles in Render Properties" % name
    if info.get("too_new"):
        problems["version"] = info["too_new"]
    if scene["camera"] is None:
        problems["camera"] = ("the scene needs an active camera, so add one, or choose one in "
                              "Scene Properties")
    if scene["frames"] < 1:
        problems["frames"] = "the frame range is empty"
    missing = sum(not f["exists"] for f in info["files"])
    if missing:
        problems["files"] = "%s missing, so %s" % (are(missing, "file"), back(info, missing))
    if "error" in (info.get("picture") or ()):
        problems["picture"] = "the picture was not made: " + info["picture"]["error"]
    return problems


def back(info, count, *more):
    """What to do about missing files. A scene from another program finds them by their names."""
    them, their = ("it", "its") if count == 1 else ("them", "their")
    ways = ["put %s back" % them]
    if info.get("source"):
        ways = ["put %s next to %s" % (them, os.path.basename(info["file"])),
                "add --textures and %s folder" % their]
    *others, last = [*ways, *more]
    return ", ".join([*others, "or " + last]) if others else last


def find_qubera_problems(info, problems):
    """What stands in the way of a render on Qubera. It takes one .blend with everything inside."""
    found = [text for kind, text in problems.items() if kind != "version"]  # of the Blender here
    outside = [f for f in info["files"] if f["exists"] and f["kind"] not in STAYS_OUTSIDE]
    if info.get("source"):
        found.append("run pack first, because Qubera renders a .blend file")
        outside = []
    for linked, where in ((False, "outside the .blend, so run pack first"),
                          (True, "used by a linked .blend, so pack that .blend in Blender first")):
        count = sum(f["linked"] == linked for f in outside)
        if count:
            found.append("%s %s" % (are(count, "file"), where))
    for kind in STAYS_OUTSIDE:
        owners = {f["owner"] for f in info["files"] if f["kind"] == kind}
        if owners:
            found.append("%s stay%s outside the .blend" % (
                plural(len(owners), kind), "s" if len(owners) == 1 else ""))
    size = info.get("blend_size", info["file_size"]) / 2 ** 30
    if size > QUBERA_GB:
        found.append("the .blend is %g GB, and Qubera takes up to %d GB" % (
            math.ceil(size * 10) / 10, QUBERA_GB))
    if tuple(int(part) for part in info["saved_with"].split(".")) > QUBERA_BLENDER:
        how = "%s it with Blender %d.%d, the one that Qubera uses"
        found.append((how + ": add --blender and its path") % (("pack",) + QUBERA_BLENDER)
                     if info.get("source") else how % (("save",) + QUBERA_BLENDER))
    return found


def review(info):
    """Add the engine and a verdict to a probe result, for its active scene."""
    scene = active_scene(info)
    engine = engine_for(scene["engine_id"])
    problems, notes = find_problems(info), []
    for_qubera = find_qubera_problems(info, problems)
    if scene["engine_source"] != "file":
        notes.append("the name of this engine comes from Blender, which says EEVEE when the add-on "
                     "of another engine is missing")
    if scene["output"].get("video"):
        notes.append("the scene is set to save a video, and the film command saves frames and "
                     "an MP4 instead")
    if scene.get("percentage", 100) != 100:
        notes.append("the scene renders at %d%% of its resolution" % scene["percentage"])
    drivers = info.get("scripted_drivers")
    if drivers:
        notes.append("%s, and the scripts in a scene stay off" % (
            "1 driver uses a Python expression" if drivers == 1 else
            "%d drivers use Python expressions" % drivers))
    if info.get("scripts"):
        notes.append("the scripts in these text blocks stay off: " + ", ".join(info["scripts"]))
    if info.get("source"):
        notes += info["source"]["notes"]
    info["review"] = {
        "scene": scene["name"],
        "engine": {"id": scene["engine_id"], "name": engine.name, "maker": engine.maker,
                   "renders": engine.renders},
        "ready": not problems,
        "problems": list(problems.values()),
        "ready_for_qubera": not for_qubera,
        "problems_for_qubera": for_qubera,
        "notes": notes,
        "notes_for_qubera": ["Qubera renders up to %s frames in one task, so send this film in %s"
                             % ("{:,}".format(QUBERA_FRAMES), plural(
                                 math.ceil(scene["frames"] / QUBERA_FRAMES), "part"))]
        if scene["frames"] > QUBERA_FRAMES else [],
    }
    return info


def to_blend(path, args, folder):
    """The .blend that Blender renders for PATH, and the report on how it was made. A .blend is
    ready as it is, and has no report."""
    if apps.kind_of(path) == "Blender":
        return path, None
    name = os.path.splitext(os.path.basename(path))[0] + ".blend"
    size = getattr(args, "resolution", None)
    with tempfile.TemporaryDirectory(prefix=".convert-", dir=folder) as tmp:
        made, blend = os.path.join(tmp, name), os.path.join(folder, name)
        report = apps.run_blender(apps.find_blender(args.blender), None, "blender_convert.py",
                                  {"file": os.path.abspath(path), "blend": made,
                                   "camera": args.camera, "animation": args.animation,
                                   "resolution": parse_resolution(size) if size else None,
                                   "textures": args.textures and os.path.abspath(args.textures),
                                   "outside": True},
                                  os.path.join(tmp, "report.json"), timeout=args.timeout)
        os.replace(made, blend)
    del report["scene_file"]
    for number, note in enumerate(report["notes"]):
        choice = re.match(r"the file has \d+ (animation|camera)s ", note)
        if choice:
            report["notes"][number] += ". Choose another with --" + choice[1]
    report["files"] = [dict(f, owner=os.path.basename(f["path"]), linked=False)
                       for f in report["files"]]
    return blend, report


def opening(path, args):
    """A line in the terminal for as long as Blender needs to open a large scene."""
    return busy("Opening %s" % os.path.basename(path), args)


@contextlib.contextmanager
def busy(text, args):
    """A line in the terminal that goes away when the work is done."""
    shown = sys.stdout.isatty() and not args.json
    if shown:
        print(text, end="\r", flush=True)
    try:
        yield
    finally:
        if shown:
            print("\x1b[K", end="", flush=True)


def probe_check(path, args, workdir):
    """What the scene holds, with a verdict, and the .blend to render."""
    blend, source = to_blend(path, args, workdir)
    frames = getattr(args, "frames", None)
    options = {"camera": None if source else args.camera,  # a new .blend has the right one
               "frames": parse_frames(frames) if frames else None}
    info = apps.run_blender(apps.find_blender(args.blender), blend, "blender_check.py", options,
                            os.path.join(workdir, "check.json"), timeout=args.timeout)
    if source:
        info.update(source=source, blend_size=info["file_size"], file=os.path.abspath(path),
                    file_size=os.path.getsize(path), files=source["files"] + info["files"])
    return review(info), blend


def shown_path(path):
    """A path inside the current folder is shown relative to it, and that folder by its name."""
    try:
        relative = os.path.relpath(os.path.realpath(path), os.path.realpath(os.getcwd()))
    except ValueError:  # another disk on Windows
        return path
    if relative == os.curdir:
        return os.path.basename(os.path.realpath(path)) or path
    return path if relative.startswith("..") else relative


def describe_source(source):
    """'USD from Maya 2025', or as much of that as the file tells."""
    words = [source["format"]]
    if source["program"]:
        words += ["from", source["program"], source["program_version"] or ""]
    return " ".join(words).strip()


def describe_contents(source):
    """'12 shapes, 3 materials, 2 textures, 1 camera', for everything that the file has."""
    names = {"meshes": "shape", "materials": "material", "images": "texture",
             "armatures": "skeleton", "cameras": "camera", "lights": "light"}
    return ", ".join(plural(source["counts"][key], name) for key, name in names.items()
                     if source["counts"].get(key))


def describe_camera(scene, source, asked=None):
    """The name of the camera. For the one in a file from another program there is a choice."""
    if not source or asked or scene["camera"] == "Added camera":
        return scene["camera"]
    return scene["camera"] + " (--camera new shows the whole model)"


def describe_samples(scene):
    cycles = scene.get("cycles")
    if cycles:
        text = str(cycles["samples"])
        if cycles["adaptive"]:
            text += ", adaptive (noise threshold %g)" % cycles["noise_threshold"]
        if cycles["denoise"]:
            text += ", denoised"
        return text
    if scene.get("eevee"):
        return str(scene["eevee"]["samples"])
    return None


def print_check(info, qubera=False):
    """What the scene holds, and what to fix first: here, or with QUBERA before you send it."""
    r = info["review"]
    scene = next(s for s in info["scenes"] if s["name"] == r["scene"])
    source = info.get("source")
    about = "Blender %s, saved with %s" % (info["app_version"], info["saved_with"])
    if source:
        about = "%s, opened with Blender %s" % (describe_source(source), info["app_version"])
    rows = [("Scene", "%s (%s)" % (os.path.basename(info["file"]), about))]
    if source:
        rows.append(("Contents", describe_contents(source)))
        if source.get("size_meters"):
            rows.append(("Size", "%s x %s x %s m" % tuple(
                "%.3g" % side for side in source["size_meters"])))
    if len(info["scenes"]) > 1:
        rows.append(("Scenes", "%d; this is %s" % (len(info["scenes"]), scene["name"])))
    engine = r["engine"]["name"]
    if r["engine"]["maker"] and r["engine"]["maker"] not in engine:
        engine += " (%s)" % r["engine"]["maker"]
    elif not r["engine"]["maker"]:
        engine = "%s (unknown engine id)" % engine
    rows.append(("Engine", engine))
    rows.append(("Frames", "%d-%d, %d frame%s at %s fps" % (
        scene["frame_start"], scene["frame_end"], scene["frames"],
        "" if scene["frames"] == 1 else "s", ("%g" % scene["fps"]))))
    rows.append(("Resolution", "%d x %d" % tuple(scene["resolution"])))
    samples = describe_samples(scene)
    if samples:
        rows.append(("Samples", samples))
    rows.append(("Camera", describe_camera(scene, source) or "none"))
    missing = [f for f in info["files"] if not f["exists"]]
    rows.append(("Files", "everything is inside" if not info["files"] else "%d used%s" % (
        len(info["files"]), ", %d missing" % len(missing) if missing else "")))
    rows += [("", "missing: " + shown_path(f["path"])) for f in missing[:MAX_LINES]]
    if len(missing) > MAX_LINES:
        rows.append(("", "and %d more" % (len(missing) - MAX_LINES)))
    if source:
        rows += [("", "looked in: " + shown_path(place)) for place in source.get("searched", ())]
        rows += labeled("Added", source["added"]) + labeled("Left out", source["lost"])
    if "picture" in info:
        rows.append(("Picture", describe_picture(info["picture"])))
    width = max(len(k) for k, _ in rows)
    for key, value in rows:
        print("  %-*s  %s" % (width, key, value))
    print()
    problems = r["problems_for_qubera"] if qubera else r["problems"]
    if problems:
        print("  Fix this first:")
        for problem in problems:
            print("  - " + problem)
    else:
        print("  Ready to render%s." % (" on Qubera" if qubera else ""))
    for note in r["notes"] + r["notes_for_qubera"] * qubera:
        print("  Note: " + note)


def labeled(label, lines):
    """A row for each line, with the label at the first one."""
    more = len(lines) - MAX_LINES
    lines = lines[:MAX_LINES] + (["and %d more" % more] if more > 0 else [])
    return [("" if number else label, line) for number, line in enumerate(lines)]


def fail(error):
    print("%s: %s" % (PROGRAM.split()[-1], error), file=sys.stderr)
    return 2


def describe_picture(picture):
    if not picture or "error" in picture:
        return "none, fix what is below first"
    *others, last = map(str, picture["frames"])
    return "%s, with %s" % (shown_path(picture["file"]), (
        "frames %s and %s" % (", ".join(others), last) if others else "frame " + last))


def make_picture(path, args, info, blend, tmp, made):
    """Save the first, the middle and the last frame side by side: small, so that it takes seconds.
    None when the scene cannot be rendered yet."""
    if set(find_problems(info)) - {"files"}:  # the picture shows where a texture is missing
        return None
    scene = active_scene(info)
    small = min(1, PICTURE_SIDE / max(scene["resolution"]))
    options = {
        "scene": scene["name"],
        "camera": None if info.get("source") else args.camera,
        "frames": spread(range(scene["frame_start"], scene["frame_end"] + 1,
                               max(1, scene["frame_step"])), 3),
        "resolution": [max(4, round(side * small)) for side in scene["resolution"]],
        "samples": min(32, scene["cycles"]["samples"]),
        "denoise": True,
        "out_dir": os.path.join(tmp, "frames"),
        "picture": os.path.join(tmp, "picture.png"),
    }
    try:
        done = apps.run_blender(apps.find_blender(args.blender), blend, "blender_render.py",
                                options, os.path.join(tmp, "picture.json"), timeout=args.timeout)
        if done.get("error"):
            return {"error": done["error"]}
        with open(options["picture"], "rb") as f:
            png = f.read()
        mark = b"tEXt" + PICTURE_MARK
        start = 33  # behind the size of the picture, which comes first in a PNG
        name = picture_name(path, os.getcwd(), made)
        with open(name, "wb") as f:
            f.write(png[:start] + struct.pack(">I", len(PICTURE_MARK)) + mark
                    + struct.pack(">I", zlib.crc32(mark)) + png[start:])
    except (apps.AppError, OSError) as error:
        return {"error": str(error)}
    return {"file": name, "frames": options["frames"]}


def picture_name(path, folder, made):
    """A name in FOLDER that is free, or that has an earlier picture of check. MADE has those of
    this run, because two scenes can have the same name."""
    stem = os.path.join(folder, os.path.splitext(os.path.basename(path))[0] + "-picture")
    for number in itertools.count(1):
        name = "%s%s.png" % (stem, "-%d" % number if number > 1 else "")
        if name.lower() not in made and (not os.path.lexists(name) or is_our_picture(name)):
            made.add(name.lower())
            return name


def is_our_picture(name):
    try:
        with open(name, "rb") as f:
            return PICTURE_MARK in f.read(200)
    except OSError:
        return False


def cmd_check(args):
    status, made = 0, set()
    if args.picture:
        output_folder(os.getcwd())
    for path in args.scenes:
        try:
            with tempfile.TemporaryDirectory(prefix="qubera-render-") as tmp:
                with opening(path, args):
                    info, blend = probe_check(path, args, tmp)
                if args.picture:
                    with busy("Making a picture of %s" % os.path.basename(path), args):
                        info["picture"] = make_picture(path, args, info, blend, tmp, made)
                    review(info)
        except apps.AppError as error:  # go on with the next scene
            status = fail("%s: %s" % (path, error))
            continue
        if args.json:
            print(json.dumps(info), flush=True)
        else:
            print(path)
            print_check(info, args.qubera)
            print(flush=True)
        if not info["review"]["ready_for_qubera" if args.qubera else "ready"]:
            status = max(status, 1)
    return status


# Pack ------------------------------------------------------------------------------------


def output_folder(path):
    """Make the folder when it is not there, and be sure that it can be written to."""
    folder = os.path.abspath(path)
    try:
        os.makedirs(folder, exist_ok=True)
    except OSError as error:
        raise apps.AppError("cannot make the folder %s: %s" % (path, error.strerror))
    if not os.access(folder, os.W_OK | os.X_OK):
        raise apps.AppError("cannot write to the folder %s" % path)
    return folder


def cmd_pack(args):
    path = args.scene
    if os.path.realpath(args.out) == os.path.dirname(os.path.realpath(path)):
        raise apps.AppError("--out is the folder of the scene itself, so choose another folder")
    out_dir = output_folder(args.out)
    from_blender = apps.kind_of(path) == "Blender"
    target = os.path.join(out_dir, os.path.basename(path) if from_blender else
                          os.path.splitext(os.path.basename(path))[0] + ".blend")
    if os.path.exists(target) and not args.replace:
        raise apps.AppError("%s is already there. Choose another folder, or add --replace to write "
                            "over it" % shown_path(target))
    if from_blender:
        with tempfile.TemporaryDirectory(prefix="qubera-render-") as tmp, opening(path, args):
            info = apps.run_blender(apps.find_blender(args.blender), path, "blender_pack.py",
                                    {"out_dir": out_dir, "camera": args.camera},
                                    os.path.join(tmp, "pack.json"), timeout=args.timeout)
        done = plural(len(info["packed_now"]), "file")
    else:
        with opening(path, args):
            blend, source = to_blend(path, args, out_dir)
        info = {"app": "blender", "scene_file": blend, "bytes": os.path.getsize(blend),
                "sha256": sha256(blend), "source": source, "packed_already": 0,
                "packed_now": [f for f in source["files"] if f["exists"]],
                "not_packed": [f for f in source["files"] if not f["exists"]]}
        done = os.path.basename(path)
    outside = info["not_packed"]
    if args.json:
        print(json.dumps(info, indent=1))
        return 1 if outside else 0
    print("Packed %s into %s" % (done, shown_path(info["scene_file"])))
    if "source" in info:
        for label, lines in (("added", source["added"]), ("left out", source["lost"])):
            for line in lines:
                print("  %s: %s" % (label, line))
    for f in outside:
        print("  %s (%s%s): %s" % (
            "stays outside" if f["exists"] else "missing", f["kind"],
            " of a linked .blend" * f["linked"], shown_path(f["path"])))
    return 1 if outside else 0


# Estimate and film -------------------------------------------------------------------------


GOLD = "\x1b[38;5;179m"


def in_color():
    return sys.stdout.isatty() and not os.environ.get("NO_COLOR")


def row(label, text, **options):
    print("%-10s%s" % (label, text), flush=True, **options)


def plural(number, word):
    return "%d %s%s" % (number, word, "" if number == 1 else "s")


def are(number, word):
    """'1 file is', '2 files are'."""
    return "%s %s" % (plural(number, word), "is" if number == 1 else "are")


def format_duration(seconds):
    seconds = int(round(seconds))
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return "%dh %02dm" % (hours, minutes)
    if minutes:
        return "%dm %02ds" % (minutes, secs)
    return "%ds" % secs


class Progress:
    """Follows a render: one line that fills up in a terminal, one line per frame in a log."""

    WIDTH = 20

    def __init__(self, total, done=0):
        self.total, self.done = total, done
        self.started, self.times = time.monotonic(), []
        self.live = sys.stdout.isatty()

    def __call__(self, line):
        kind, rest = line.split(" ", 1)
        if kind == "QR-DEVICE":
            row("Hardware", describe_device(json.loads(rest)))
            if self.live:
                self.draw()
        else:
            frame, seconds = rest.split()
            self.done += 1
            self.times.append(float(seconds))
            if self.live:
                self.draw()
            else:
                row("Frame", "%s in %.1fs" % (frame, self.times[-1]))

    def draw(self):
        text = "%d of %d" % (self.done, self.total)
        later = self.times[1:]  # the first frame also loads the scene
        if self.done == self.total:
            text += " in " + format_duration(time.monotonic() - self.started)
        elif later:
            text += ", about %s to go" % format_duration(
                sum(later) / len(later) * (self.total - self.done))
        full = self.WIDTH * self.done // self.total
        bar = "\u2501" * full + "\u2500" * (self.WIDTH - full)
        if in_color():
            bar = GOLD + bar + "\x1b[0m"
        row("Frames", "%s  %s\x1b[K" % (bar, text), end="\n" if self.done == self.total else "\r")

    def stop(self):
        """Leave the last line of a render that did not finish in place."""
        if self.live and self.done < self.total:
            print()
        self.live = False


def describe_device(device):
    names = [name.split(" (")[0] for name in device["names"]]
    return "%s with Blender %s" % (
        ", ".join(dict.fromkeys(names)) or device["type"], device["blender"])


def describe_render(path, options, scene):
    size = options.get("resolution") or [
        side * scene.get("percentage", 100) // 100 for side in scene["resolution"]]
    return "%s, %s of %d x %d with %s" % (
        os.path.basename(path), plural(len(options["frames"]), "frame"), size[0], size[1],
        plural(options.get("samples") or scene["cycles"]["samples"], "sample"))


def describe_scene(args, options, info):
    """What there is to see in this film, before it starts."""
    scene, source = active_scene(info), info.get("source")
    row("Scene", describe_render(args.scene, options, scene))
    notes, wide, high = [], *scene["resolution"]
    if source:
        if scene["camera"] != "Added camera":
            row("Camera", describe_camera(scene, source, args.camera))
        for label, text in labeled("Added", source["added"]) + labeled("Left out", source["lost"]):
            row(label, text)
        notes += source["notes"]
    if options["frames"][0] < scene["frame_start"] or options["frames"][-1] > scene["frame_end"]:
        notes.append("the scene itself runs from frame %d to %d" % (
            scene["frame_start"], scene["frame_end"]))
    size = options.get("resolution") or (wide, high)
    if abs(size[0] * high / (size[1] * wide) - 1) > 0.01:
        part = min(size[0] / wide, size[1] / high)
        notes.append("the scene is made for %d x %d, so look at the edges of the picture. "
                     "--resolution %dx%d shows all of it" % (
                         wide, high, round(wide * part), round(high * part)))
    for label, text in labeled("Note", notes):
        row(label, text)


def render_options(args, info):
    scene = active_scene(info)
    start, end = scene["frame_start"], scene["frame_end"]
    frames = parse_frames(args.frames) if args.frames else list(
        range(start, end + 1, max(1, scene["frame_step"])))
    if info.get("source") and len(frames) > 1 and start < end and (
            frames[-1] < start or frames[0] > end):  # nothing moves there
        raise apps.AppError("the animation runs from frame %d to %d, so choose frames in there, "
                            "like --frames %d-%d" % (
                                start, end, start, min(start + len(frames) - 1, end)))
    options = {
        "scene_file": os.path.basename(args.scene),
        "scene": scene["name"],
        "camera": None if info.get("source") else args.camera,
        "asked": [args.camera, args.animation],
        "frames": frames,
        "device": args.device,
        "threads": args.threads,
        "format": "OPEN_EXR" if getattr(args, "format", "png") == "exr" else "PNG",
    }
    if args.resolution:
        options["resolution"] = list(parse_resolution(args.resolution))
    if args.samples:
        options["samples"] = args.samples
    if info.get("source"):
        options["source"] = {key: info["source"][key] for key in (
            "format", "program", "program_version", "added", "lost", "notes")}
    return options


def ready_for_render(path, args, tmp):
    with opening(path, args):
        info, blend = probe_check(path, args, tmp)
    problems = find_problems(info)
    if args.allow_missing:
        problems.pop("files", None)
    elif "files" in problems:
        names = [shown_path(f["path"]) for f in info["files"] if not f["exists"]]
        more = " and %d more" % (len(names) - 3) if len(names) > 3 else ""
        how = back(info, len(names), "add --allow-missing")
        problems["files"] = "%s missing (%s%s). %s" % (
            are(len(names), "file"), ", ".join(names[:3]), more, how[0].upper() + how[1:])
    if problems:
        raise apps.AppError("fix this first: " + "; ".join(problems.values()))
    return info, blend


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def fingerprint(info, options):
    """The same for the same scene with the same files and settings, and different otherwise."""
    parts = [sha256(info["file"]), info["app_version"]]
    if info.get("source"):
        parts.append(info["source"].get("converter"))
    parts += [options.get(key) for key in ("scene", "asked", "resolution", "samples", "format")]
    patterns = set()
    for file in info["files"]:
        path, end = os.path.splitext(glob.escape(file["path"]))
        if file["kind"] in ("image sequence", "volume"):  # all of it, for frames that come later
            path = re.sub(r"\d+(?=[^\d/\\]*$)", "[0-9]*", path)
        patterns.add(path + end)
    for path in sorted(path for pattern in patterns for path in glob.glob(pattern)):
        if os.path.exists(path):
            about = os.stat(path)
            parts.append([path, about.st_size, about.st_mtime_ns])
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def read_manifest(folder):
    """What an earlier run of this tool wrote about the frames in FOLDER, or None."""
    try:
        with open(os.path.join(folder, "manifest.json"), encoding="utf-8") as f:
            earlier = json.load(f)
        return earlier if "fingerprint" in earlier else None
    except (OSError, ValueError, TypeError):  # no manifest, or not one of ours
        return None


def frames_there(folder, earlier):
    """The frames that EARLIER tells about, as long as their files are in FOLDER."""
    try:
        return [frame for frame in earlier["frames"] + earlier.get("other_frames", [])
                if FRAME_FILE.match(frame["file"])
                and os.path.isfile(os.path.join(folder, frame["file"]))]
    except (KeyError, TypeError):
        return []


def finished_frames(folder, earlier):
    """The frames that an earlier run of the same render made, if they are still the same."""
    return [frame for frame in frames_there(folder, earlier) if "frame" in frame
            and sha256(os.path.join(folder, frame["file"])) == frame.get("sha256")]


def refuse_other_files(folder):
    """Stop when a render replaces files in this folder that did not come from this tool."""
    for name in sorted(os.listdir(folder)):
        if name in ("manifest.json", "film.mp4") or FRAME_FILE.match(name):
            raise apps.AppError("%s is already there, and not from this tool, so choose another "
                                "folder" % shown_path(os.path.join(folder, name)))


def make_room(folder, earlier, replace):
    """Keep the frames of an earlier render safe, or take them away for who says REPLACE."""
    there = frames_there(folder, earlier)
    if not there:
        return
    if not replace:
        about = plural(len(there), "frame")
        if earlier.get("scene_file"):
            about += " of %s" % earlier["scene_file"]
        if earlier.get("resolution") and earlier.get("samples"):
            about += " at %d x %d with %s" % (
                *earlier["resolution"], plural(earlier["samples"], "sample"))
        raise apps.AppError("%s already has %s, and this render is different. Choose another "
                            "folder, or add --replace to delete %s first" % (
                                shown_path(folder), about, "it" if len(there) == 1 else "them"))
    for name in [frame["file"] for frame in there] + ["film.mp4", "manifest.json"]:
        with contextlib.suppress(FileNotFoundError):
            os.remove(os.path.join(folder, name))


def cmd_film(args):
    with tempfile.TemporaryDirectory(prefix="qubera-render-") as tmp:
        info, blend = ready_for_render(args.scene, args, tmp)
        options = render_options(args, info)
        folder = options["out_dir"] = output_folder(args.out)
        manifest = os.path.join(folder, "manifest.json")
        mark, earlier = fingerprint(info, options), read_manifest(folder)
        if earlier is None:
            refuse_other_files(folder)
        elif args.replace or earlier["fingerprint"] != mark:
            make_room(folder, earlier, args.replace)
            earlier = None
        there, wanted = finished_frames(folder, earlier), set(options["frames"])
        finished = [frame for frame in there if frame["frame"] in wanted]
        options.update(finished=finished, fingerprint=mark, tool="qubera-render " + __version__,
                       other_frames=[frame for frame in there if frame["frame"] not in wanted])
        progress = None
        if not args.json:
            describe_scene(args, options, info)
            if finished:
                row("Finished", plural(len(finished), "frame") + " from the last time")
            progress = Progress(len(options["frames"]), len(finished))
        blender = apps.find_blender(args.blender)
        try:
            made = apps.run_blender(blender, blend, "blender_render.py", options,
                                    manifest, on_line=progress, timeout=args.timeout)
        except KeyboardInterrupt:
            if progress:
                progress.stop()
                print("Stopped after %d of %d frames. Run the same command again%s for the rest"
                      % (progress.done, progress.total, " without --replace" * args.replace),
                      file=sys.stderr)
            return 130
        finally:
            if progress:
                progress.stop()
        if "error" not in made and options["format"] == "PNG" and len(made["frames"]) > 1:
            film = {"folder": folder, "files": [frame["file"] for frame in made["frames"]],
                    "resolution": made["resolution"], "fps": made["fps"],
                    "fps_base": made["fps_base"], "film": os.path.join(folder, "film.mp4")}
            joined = apps.run_blender(blender, None, "blender_film.py", film,
                                      os.path.join(tmp, "film.json"), timeout=args.timeout)
            made["film"] = {"file": "film.mp4", "bytes": joined["bytes"],
                            "sha256": sha256(film["film"])}
            apps.write_json(manifest, made)
    if args.json:
        print(json.dumps(made, indent=1))
    if made.get("error"):
        return fail(made["error"])
    if not args.json:
        if "film" in made:
            row("Film", shown_path(os.path.join(folder, "film.mp4")))
        elif len(made["frames"]) == 1:
            row("Picture", shown_path(os.path.join(folder, made["frames"][0]["file"])))
        else:
            row("Pictures", shown_path(folder))
    return 0


def estimate_from(times, frame_count):
    """The first frame as measured (it also loads the scene), the others at the mean of the
    later test frames."""
    first = times[0]
    later = times[1:] or times
    per_frame = sum(later) / len(later)
    total = first + per_frame * (frame_count - 1)
    return {
        "test_frames": len(times),
        "first_frame": round(first, 3),
        "seconds_per_frame": round(per_frame, 3),
        "frames": frame_count,
        "total_seconds": round(total, 1),
        "hours": round(total / 3600, 4),
    }


def cmd_estimate(args):
    with tempfile.TemporaryDirectory(prefix="qubera-render-") as tmp:
        info, blend = ready_for_render(args.scene, args, tmp)
        options = render_options(args, info)
        if not args.json:
            describe_scene(args, options, info)
        frames = options["frames"]
        options["frames"] = spread(frames, args.test_frames)
        options["out_dir"] = os.path.join(tmp, "frames")
        progress = None if args.json else Progress(len(options["frames"]))
        try:
            made = apps.run_blender(apps.find_blender(args.blender), blend,
                                    "blender_render.py", options,
                                    os.path.join(tmp, "manifest.json"),
                                    on_line=progress, timeout=args.timeout)
        finally:
            if progress:
                progress.stop()
    if made.get("error"):
        raise apps.AppError(made["error"])
    result = estimate_from([f["seconds"] for f in made["frames"]], len(frames))
    result.update({"device": made["device"], "resolution": made["resolution"],
                   "samples": made["samples"]})
    if args.json:
        print(json.dumps(result, indent=1))
        return 0
    if len(made["frames"]) == 1:
        row("Time", "%.2fs for each frame" % result["seconds_per_frame"])
    else:
        row("Time", "%.2fs for each frame, and %.2fs for the first one" % (
            result["seconds_per_frame"], result["first_frame"]))
    row("Film", "about %s to render %s" % (
        format_duration(result["total_seconds"]), plural(len(frames), "frame")))
    return 0


# Example -----------------------------------------------------------------------------------


def cmd_example(args):
    if not args.out.lower().endswith((".blend", ".usdz", ".fbx", ".glb", ".abc")):
        raise apps.AppError("the name of the scene ends in .blend, .usdz, .fbx, .glb or .abc")
    if os.path.exists(args.out):
        raise apps.AppError("%s is already there, so choose another name" % args.out)
    output_folder(os.path.dirname(os.path.abspath(args.out)))
    settings = ["--frames", str(args.frames), "--samples", str(args.samples),
                "--resolution", "%dx%d" % parse_resolution(args.resolution),
                "--engine", args.engine] + ["--missing"] * args.missing
    apps.make_example(apps.find_blender(args.blender), args.out, settings, args.timeout)
    made = [args.out]
    if apps.kind_of(args.out) == "Blender":  # every other kind has its picture inside
        made.append(os.path.join(os.path.dirname(args.out), "textures", "teapot-floor.png"))
    print("Saved %s, a gold teapot that turns around in %s" % (
        " and ".join(map(shown_path, made)), plural(args.frames, "frame")))
    return 0


# Engines -----------------------------------------------------------------------------------


def cmd_engines(args):
    rows = [{"engine": engine.name, "maker": engine.maker,
             "ids": sorted(k for k, v in BLENDER_IDS.items() if v == engine.key),
             "renders": engine.renders} for engine in ENGINES.values()]
    if args.json:
        print(json.dumps(rows, indent=1))
        return 0
    table = [("Engine", "Maker", "ID", "On Qubera")]
    table += [(row["engine"], row["maker"], ", ".join(row["ids"]), "yes" if row["renders"] else "-")
              for row in rows]
    widths = [max(len(line[i]) for line in table) for i in range(len(table[0]) - 1)]
    for line in table:
        print("  ".join(cell.ljust(width) for cell, width in zip(line, widths)) + "  " + line[-1])
    return 0


# Main --------------------------------------------------------------------------------------


class Parser(argparse.ArgumentParser):
    def error(self, message):
        """Python asks for --out in the words of a programmer."""
        if message == "the following arguments are required: --out":
            message = "add --out and a folder, like --out robot"
        super().error(message)


def build_parser():
    parser = Parser(
        prog=PROGRAM,
        description="Check, pack, time and render 3D scenes from the command line.",
    )
    parser.add_argument("--version", action="version", version="qubera-render " + __version__)
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    def blender(p):
        p.add_argument("--blender", metavar="PATH",
                       help="the Blender to use (default: the newest one)")
        p.add_argument("--timeout", type=number(1), metavar="SECONDS",
                       help="stop Blender when it runs longer than this")

    def common(p):
        p.add_argument("--camera", metavar="NAME", help="another camera, by its name. In a file "
                       "from another program, --camera new adds one that shows the whole "
                       "model (default: the active one)")
        p.add_argument("--animation", metavar="NAME", help="another animation in an FBX or glTF "
                       "file, by its name (default: the first one)")
        p.add_argument("--textures", metavar="FOLDER", help="where the textures of a file from "
                       "another program are, when they are not next to it")
        blender(p)
        p.add_argument("--json", action="store_true", help="print the result as JSON")

    def render_settings(p):
        p.add_argument("--frames", help="frames to render, like 1-48 or 1,5,10-20 "
                       "(default: the scene's own)")
        p.add_argument("--resolution", help="720, 1080, 1440, 2160 or WIDTHxHEIGHT "
                       "(default: the scene's own)")
        p.add_argument("--samples", type=number(1),
                       help="Cycles samples (default: the scene's own)")
        p.add_argument("--device", choices=("auto", "cpu", "gpu"), default="auto",
                       help="auto takes your GPU when Cycles can use it (default: auto)")
        p.add_argument("--threads", type=number(0), default=0, help="CPU threads, 0 for all")
        p.add_argument("--allow-missing", action="store_true",
                       help="render even when files are missing")

    p = sub.add_parser("example", help="make a scene to try: a gold teapot that turns around")
    p.add_argument("out", metavar="SCENE",
                   help="where to save it, like teapot.blend or teapot.usdz")
    p.add_argument("--frames", type=number(1), default=24, help="default: 24")
    p.add_argument("--resolution", default="640x360", help="default: 640x360")
    p.add_argument("--samples", type=number(1), default=32, help="default: 32")
    p.add_argument("--engine", default="CYCLES", help="save it for another engine, like eevee")
    p.add_argument("--missing", action="store_true",
                   help="add a texture with a missing file, to see what check says")
    blender(p)
    p.set_defaults(func=cmd_example)

    p = sub.add_parser("check", help="read a scene, and say whether it is ready to render")
    p.add_argument("scenes", nargs="+", metavar="SCENE", help=SCENE)
    p.add_argument("--picture", action="store_true", help="save a small picture of the first, the "
                   "middle and the last frame, in the current folder")
    p.add_argument("--qubera", action="store_true", help="say what to do for a render on Qubera")
    common(p)
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("estimate", help="time a few frames, and work out the total render time")
    p.add_argument("scene", metavar="SCENE", help=SCENE)
    render_settings(p)
    p.add_argument("--test-frames", type=number(1), default=3, metavar="N",
                   help="frames to render for the measurement (default: 3)")
    common(p)
    p.set_defaults(func=cmd_estimate)

    p = sub.add_parser("film", help="render the frames, and join them into one film")
    p.add_argument("scene", metavar="SCENE", help=SCENE)
    p.add_argument("--out", required=True, metavar="FOLDER",
                   help="folder for the frames and the film")
    render_settings(p)
    p.add_argument("--format", choices=("png", "exr"), default="png",
                   help="exr saves 16-bit frames for compositing, in place of the PNGs "
                        "and the film (default: png)")
    p.add_argument("--replace", action="store_true",
                   help="delete the earlier render in that folder first")
    common(p)
    p.set_defaults(func=cmd_film)

    p = sub.add_parser("pack", help="put a scene and the files it uses in one .blend")
    p.add_argument("scene", metavar="SCENE", help=SCENE)
    p.add_argument("--out", required=True, metavar="FOLDER", help="folder for the packed scene")
    p.add_argument("--replace", action="store_true",
                   help="write over the .blend that is already in that folder")
    common(p)
    p.set_defaults(func=cmd_pack)

    p = sub.add_parser("engines", help="list the render engines that check recognizes")
    p.add_argument("--json", action="store_true", help="print the list as JSON")
    p.set_defaults(func=cmd_engines)
    return parser


def suggestion(path):
    """The scene in the same folder with almost this name."""
    folder, name = os.path.split(path)
    with contextlib.suppress(OSError):
        scenes = [other for other in os.listdir(folder or os.curdir)
                  if os.path.splitext(other)[1].lower() in apps.KINDS]
        for close in difflib.get_close_matches(name, scenes, 1):
            return ". Did you mean %s?" % os.path.join(folder, close)
    return ""


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):  # a console may not know every letter of a name
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    if os.name == "nt":
        os.system("")  # turns on the colors of the older Windows console
    parser = build_parser()
    args, others = parser.parse_known_args(argv)
    if others:
        parser.error("unrecognized arguments: %s%s" % (" ".join(others), "" if others[0].startswith(
            "-") else " (put quotes around a path with spaces)"))
    if not args.command:
        parser.print_help()
        return 2
    for name in ("scene", "scenes"):
        paths = getattr(args, name, None)
        for path in ([paths] if isinstance(paths, str) else paths or []):
            if os.path.isdir(path):
                return fail("%s is a folder, so choose the scene in it" % path)
            if not os.path.isfile(path):
                return fail("%s: no such file%s" % (path, suggestion(path) or (
                    ". Drag the file into the terminal to fill in its path")))
            if path.lower().endswith(".blend"):
                if getattr(args, "animation", None):
                    return fail("%s: choose the animation in Blender, and save the scene" % path)
                if getattr(args, "textures", None):
                    return fail("%s: in Blender, choose File > External Data > Find Missing Files, "
                                "and save the scene" % path)
    textures = getattr(args, "textures", None)
    if textures and not os.path.isdir(textures):
        return fail("--textures %s: no such folder. Drag the folder into the terminal to fill in "
                    "its path" % textures)
    try:
        code = args.func(args)
        sys.stdout.flush()
        return code
    except (apps.AppError, ValueError) as error:
        return fail(error)
    except BrokenPipeError:  # a program that reads along, like head, has seen enough
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
