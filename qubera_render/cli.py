"""Check, pack, time and render 3D scenes from the command line."""

import argparse
import contextlib
import glob
import hashlib
import json
import math
import os
import re
import sys
import tempfile
import time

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
PROGRAM = "qubera-render"


# Parsing ---------------------------------------------------------------------------------


def parse_frames(spec):
    """'1-48' or '1,5,10-20' -> sorted list of frame numbers."""
    frames = set()
    for part in spec.replace(" ", "").split(","):
        if not part:
            continue
        if "-" in part[1:]:
            cut = part.index("-", 1)
            start, end = int(part[:cut]), int(part[cut + 1:])
            if end < start:
                raise ValueError("frame range %s runs backwards" % part)
            if end - start + 1 > MAX_FRAMES:
                raise ValueError("frame range %s is longer than %d frames" % (part, MAX_FRAMES))
            frames.update(range(start, end + 1))
        else:
            frames.add(int(part))
        if len(frames) > MAX_FRAMES:
            raise ValueError("more than %d frames" % MAX_FRAMES)
    if not frames:
        raise ValueError("no frames in %r" % spec)
    return sorted(frames)


def parse_resolution(spec):
    """'1080', '4k' or '1280x720' -> (width, height)."""
    key = spec.lower()
    if key in RESOLUTIONS:
        return RESOLUTIONS[key]
    try:
        width, height = (int(v) for v in key.split("x"))
    except ValueError:
        raise ValueError("resolution must be 720, 1080, 1440, 2160 or WIDTHxHEIGHT")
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
        problems["camera"] = "the scene needs an active camera"
    if scene["frames"] < 1:
        problems["frames"] = "the frame range is empty"
    missing = sum(not f["exists"] for f in info["files"])
    if missing:
        problems["files"] = "%s missing" % are(missing, "file")
    return problems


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
        found.append("%s it with Blender %d.%d, the one that Qubera uses" % (
            ("pack" if info.get("source") else "save",) + QUBERA_BLENDER))
    return found


def review(info):
    """Add the engine and a verdict to a probe result, for its active scene."""
    scene = active_scene(info)
    engine = engine_for(scene["engine_id"])
    problems, notes = find_problems(info), []
    for_qubera = find_qubera_problems(info, problems)
    if scene["engine_source"] != "file":
        notes.append("this engine comes from Blender, which says EEVEE when the add-on of "
                     "another engine is missing")
    if scene["output"].get("video"):
        notes.append("the scene writes a video, and film writes frames and an MP4")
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
    blend = os.path.join(folder, os.path.splitext(os.path.basename(path))[0] + ".blend")
    with tempfile.TemporaryDirectory(prefix="qubera-render-") as tmp:
        report = apps.run_blender(apps.find_blender(args.blender), None, "blender_convert.py",
                                  {"file": os.path.abspath(path), "blend": blend,
                                   "camera": args.camera, "outside": True},
                                  os.path.join(tmp, "report.json"), timeout=args.timeout)
    del report["scene_file"]
    report["files"] = [dict(f, owner=os.path.basename(f["path"]), linked=False)
                       for f in report["files"]]
    return blend, report


@contextlib.contextmanager
def opening(path, args):
    """A line in the terminal for as long as Blender needs to open a large scene."""
    shown = sys.stdout.isatty() and not args.json
    if shown:
        print("Opening %s" % os.path.basename(path), end="\r", flush=True)
    try:
        yield
    finally:
        if shown:
            print("\x1b[K", end="", flush=True)


def probe_check(path, args, workdir):
    """What the scene holds, with a verdict, and the .blend to render."""
    blend, source = to_blend(path, args, workdir)
    frames = getattr(args, "frames", None)
    options = {"camera": args.camera, "frames": parse_frames(frames) if frames else None}
    info = apps.run_blender(apps.find_blender(args.blender), blend, "blender_check.py", options,
                            os.path.join(workdir, "check.json"), timeout=args.timeout)
    if source:
        info.update(source=source, blend_size=info["file_size"], file=os.path.abspath(path),
                    file_size=os.path.getsize(path), files=source["files"] + info["files"])
    return review(info), blend


def shown_path(path, folder=None):
    """A path inside FOLDER (the scene's, or else the current one) is shown relative to it."""
    folder = os.path.realpath(folder or os.getcwd())
    real = os.path.realpath(path)
    try:
        relative = os.path.relpath(real, folder)
    except ValueError:
        return path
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
    rows.append(("Camera", scene["camera"] or "none"))
    missing = [f for f in info["files"] if not f["exists"]]
    rows.append(("Files", "everything is inside" if not info["files"] else "%d used%s" % (
        len(info["files"]), ", %d missing" % len(missing) if missing else "")))
    folder = os.path.dirname(os.path.abspath(info["file"]))
    rows += [("", "missing: " + shown_path(f["path"], folder)) for f in missing[:MAX_LINES]]
    if len(missing) > MAX_LINES:
        rows.append(("", "and %d more" % (len(missing) - MAX_LINES)))
    if source:
        rows += labeled("Added", source["added"]) + labeled("Left out", source["lost"])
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


def cmd_check(args):
    status = 0
    for path in args.scenes:
        try:
            with tempfile.TemporaryDirectory(prefix="qubera-render-") as tmp, opening(path, args):
                info, _ = probe_check(path, args, tmp)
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
    folder = os.path.dirname(os.path.abspath(path))
    if os.path.realpath(args.out) == os.path.realpath(folder):
        raise apps.AppError("--out must be another folder than the scene's own folder")
    out_dir = output_folder(args.out)
    if apps.kind_of(path) == "Blender":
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
        state = "found" if f["exists"] else "missing"
        kind = f["kind"] + " of a linked .blend" * f["linked"]
        print("  not packed (%s, %s): %s" % (kind, state, shown_path(f["path"], folder)))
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
            row("Machine", describe_device(json.loads(rest)))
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


def describe_scene(path, options, info):
    row("Scene", describe_render(path, options, active_scene(info)))
    if info.get("source"):
        for label, text in labeled("Added", info["source"]["added"]) + labeled(
                "Left out", info["source"]["lost"]):
            row(label, text)


def render_options(args, info):
    scene = active_scene(info)
    frames = parse_frames(args.frames) if args.frames else list(
        range(scene["frame_start"], scene["frame_end"] + 1, max(1, scene["frame_step"])))
    options = {
        "scene": scene["name"],
        "camera": args.camera,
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
        folder = os.path.dirname(os.path.abspath(path))
        names = [shown_path(f["path"], folder) for f in info["files"] if not f["exists"]]
        more = " and %d more" % (len(names) - 3) if len(names) > 3 else ""
        problems["files"] += " (%s%s). Put %s back, or add --allow-missing" % (
            ", ".join(names[:3]), more, "it" if len(names) == 1 else "them")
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
    parts += [options.get(key) for key in ("scene", "camera", "resolution", "samples", "format")]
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


def refuse_other_files(folder):
    """Stop when a render replaces files in this folder that did not come from this tool."""
    try:
        with open(os.path.join(folder, "manifest.json"), encoding="utf-8") as f:
            if "fingerprint" in json.load(f):
                return
    except (OSError, ValueError, TypeError):  # no manifest, or not one of ours
        pass
    for name in sorted(os.listdir(folder)):
        if name in ("manifest.json", "film.mp4") or re.match(r"frame_-?\d+\.(png|exr)$", name):
            raise apps.AppError("%s is already there, and not from this tool, so choose another "
                                "folder" % shown_path(os.path.join(folder, name)))


def finished_frames(manifest, mark, wanted):
    """Frames that an earlier run of the same render already made, if they are still the same."""
    folder = os.path.dirname(manifest)

    def unchanged(frame):
        path = os.path.join(folder, frame["file"])
        return os.path.isfile(path) and sha256(path) == frame["sha256"]

    try:
        with open(manifest, encoding="utf-8") as f:
            earlier = json.load(f)
        if earlier["fingerprint"] != mark:
            return []
        return [frame for frame in earlier["frames"]
                if frame["frame"] in wanted and unchanged(frame)]
    except (OSError, ValueError, KeyError, TypeError):  # no manifest, or not one of ours
        return []


def cmd_film(args):
    with tempfile.TemporaryDirectory(prefix="qubera-render-") as tmp:
        info, blend = ready_for_render(args.scene, args, tmp)
        options = render_options(args, info)
        folder = options["out_dir"] = output_folder(args.out)
        refuse_other_files(folder)
        manifest = os.path.join(folder, "manifest.json")
        mark = fingerprint(info, options)
        finished = finished_frames(manifest, mark, set(options["frames"]))
        options.update(finished=finished, fingerprint=mark, tool="qubera-render " + __version__)
        progress = None
        if not args.json:
            describe_scene(args.scene, options, info)
            if finished:
                row("Finished", plural(len(finished), "frame") + " from the last time")
            progress = Progress(len(options["frames"]), len(finished))
        blender = apps.find_blender(args.blender)
        try:
            made = apps.run_blender(blender, blend, "blender_render.py", options,
                                    manifest, on_line=progress, timeout=args.timeout)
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
            describe_scene(args.scene, options, info)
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
    row("Film", "about %s for %s" % (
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


def build_parser():
    parser = argparse.ArgumentParser(
        prog=PROGRAM,
        description="Check, pack, time and render 3D scenes from the command line.",
    )
    parser.add_argument("--version", action="version", version="qubera-render " + __version__)
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    def blender(p):
        p.add_argument("--blender", metavar="PATH",
                       help="the Blender to use (default: the newest one)")
        p.add_argument("--timeout", type=number(1), metavar="SECONDS",
                       help="stop the app when one run takes longer than this")

    def common(p):
        p.add_argument("--camera", metavar="NAME", help="another camera in the scene "
                       "(default: the active one)")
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
                       help="render with the files that it finds")

    p = sub.add_parser("example", help="make a scene to try: a gold teapot that turns around")
    p.add_argument("out", metavar="SCENE",
                   help="where to save it, like teapot.blend or teapot.usdz")
    p.add_argument("--frames", type=number(1), default=24, help="default: 24")
    p.add_argument("--resolution", default="640x360", help="default: 640x360")
    p.add_argument("--samples", type=number(1), default=32, help="default: 32")
    p.add_argument("--engine", default="CYCLES", help="save it for another engine, like eevee")
    p.add_argument("--missing", action="store_true", help="also use a texture that is gone")
    blender(p)
    p.set_defaults(func=cmd_example)

    p = sub.add_parser("check", help="read a scene, and say whether it is ready")
    p.add_argument("scenes", nargs="+", metavar="SCENE")
    p.add_argument("--qubera", action="store_true", help="say what to do for a render on Qubera")
    common(p)
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("estimate", help="time a few frames, and work out the whole film")
    p.add_argument("scene", metavar="SCENE")
    render_settings(p)
    p.add_argument("--test-frames", type=number(1), default=3, metavar="N",
                   help="frames to render for the measurement (default: 3)")
    common(p)
    p.set_defaults(func=cmd_estimate)

    p = sub.add_parser("film", help="render the frames, and join them to one film")
    p.add_argument("scene", metavar="SCENE")
    p.add_argument("--out", required=True, metavar="FOLDER",
                   help="folder for the frames and the film")
    render_settings(p)
    p.add_argument("--format", choices=("png", "exr"), default="png",
                   help="exr is for compositing, with 16 bits for each color "
                        "(default: png)")
    common(p)
    p.set_defaults(func=cmd_film)

    p = sub.add_parser("pack", help="put a scene and the files it uses in one .blend")
    p.add_argument("scene", metavar="SCENE")
    p.add_argument("--out", required=True, metavar="FOLDER", help="folder for the packed scene")
    common(p)
    p.set_defaults(func=cmd_pack)

    p = sub.add_parser("engines", help="list the render engines that check recognizes")
    p.add_argument("--json", action="store_true", help="print the list as JSON")
    p.set_defaults(func=cmd_engines)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 2
    for name in ("scene", "scenes"):
        paths = getattr(args, name, None)
        for path in ([paths] if isinstance(paths, str) else paths or []):
            if not os.path.isfile(path):
                return fail("%s: no such file" % path)
    try:
        return args.func(args)
    except (apps.AppError, ValueError) as error:
        return fail(error)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
