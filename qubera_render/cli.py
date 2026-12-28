"""Check, pack, time and render 3D scenes from the command line."""

import argparse
import hashlib
import json
import os
import sys
import tempfile
import time

from . import __version__, apps
from .engines import BLENDER_IDS, C4D_IDS, ENGINES, QUBERA_BLENDER, engine_for

RESOLUTIONS = {
    "720": (1280, 720),
    "1080": (1920, 1080),
    "1440": (2560, 1440),
    "2160": (3840, 2160),
    "4k": (3840, 2160),
}
MAX_FRAMES = 100000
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


def number(kind, least):
    """An argument type: a number of this KIND that is at least LEAST."""

    def parse(text):
        try:
            value = kind(text)
        except ValueError:
            value = None
        if value is None or not value >= least:
            raise argparse.ArgumentTypeError("%r is not a number of %g or more" % (text, least))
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
    engine = engine_for(info["app"], scene["engine_id"])
    if not engine.renders:
        name = "the unknown engine " + engine.name if engine.key == "unknown" else engine.name
        problems["engine"] = "the scene uses %s, %s" % (name, {
            "blender": "so choose Cycles in Render Properties",
            "c4d": "and Qubera renders Blender scenes with Cycles"}[info["app"]])
    if info.get("too_new"):
        problems["version"] = info["too_new"]
    if scene["camera"] is None:
        problems["camera"] = "the scene has no active camera"
    if scene["frames"] < 1:
        problems["frames"] = "the frame range is empty"
    missing = sum(not f["exists"] for f in info["files"])
    if missing:
        problems["files"] = "%d file%s missing" % (missing, "" if missing == 1 else "s")
    return problems


def opens_on_qubera(info):
    saved = info.get("saved_with")
    return not saved or tuple(int(part) for part in saved.split(".")[:2]) <= QUBERA_BLENDER


def review(info):
    """Add the engine and a verdict to a probe result, for its active scene."""
    scene = active_scene(info)
    engine = engine_for(info["app"], scene["engine_id"])
    problems, notes = list(find_problems(info).values()), []
    if scene["engine_source"] != "file":
        notes.append("the engine could not be read from the file; Blender reports EEVEE when the "
                     "add-on of an engine is missing")
    if scene["output"].get("video"):
        notes.append("the scene writes a video; this tool renders the frames and joins them itself")
    if scene.get("percentage", 100) != 100:
        notes.append("the scene renders at %d%% of its resolution" % scene["percentage"])
    drivers = info.get("scripted_drivers")
    if drivers:
        notes.append("%s; scripts in a scene do not run here" % (
            "1 driver uses a Python expression" if drivers == 1 else
            "%d drivers use Python expressions" % drivers))
    if info.get("scripts"):
        notes.append("text blocks that register scripts do not run: %s" % ", ".join(info["scripts"]))
    for plugin in info.get("missing_plugins", []):
        notes.append(
            "plugin %d (%s %s) is not installed on this machine"
            % (plugin["id"], plugin["kind"], plugin["name"])
        )
    if not opens_on_qubera(info):
        notes.append("the scene was saved with Blender %s, and Qubera renders with %d.%d" % (
            (info["saved_with"],) + QUBERA_BLENDER))
    info["review"] = {
        "scene": scene["name"],
        "engine": {"id": scene["engine_id"], "name": engine.name, "maker": engine.maker,
                   "renders": engine.renders},
        "ready": not problems,
        "ready_for_qubera": not problems and opens_on_qubera(info),
        "problems": problems,
        "notes": notes,
    }
    return info


def probe_check(path, args, workdir):
    result = os.path.join(workdir, "check.json")
    if apps.app_for(path) == "blender":
        info = apps.run_blender(apps.find_blender(args.blender), path, "blender_check.py", {},
                                result, timeout=args.timeout)
    else:
        info = apps.run_c4d(apps.find_c4dpy(args.c4dpy), path, "c4d_check.py", {}, result,
                            timeout=args.timeout)
    return review(info)


def shown_path(path, folder=None):
    """A path inside FOLDER (the scene's, or else the current one) is shown relative to it."""
    folder = os.path.realpath(folder or os.getcwd())
    real = os.path.realpath(path)
    try:
        relative = os.path.relpath(real, folder)
    except ValueError:
        return path
    return path if relative.startswith("..") else relative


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


def print_check(info):
    r = info["review"]
    scene = next(s for s in info["scenes"] if s["name"] == r["scene"])
    app = "Blender" if info["app"] == "blender" else "Cinema 4D"
    rows = [("Scene", "%s (%s %s)" % (os.path.basename(info["file"]), app, info["app_version"]))]
    if info.get("saved_with"):
        rows[0] = (rows[0][0], rows[0][1][:-1] + ", saved with %s)" % info["saved_with"])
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
    files = info["files"]
    missing = [f for f in files if not f["exists"]]
    rows.append(("Files", "%d used, %d missing, %d packed" % (
        len(files), len(missing), info.get("packed_files", 0))))
    width = max(len(k) for k, _ in rows)
    for key, value in rows:
        print("  %-*s  %s" % (width, key, value))
    folder = os.path.dirname(os.path.abspath(info["file"]))
    for f in missing:
        print("  %-*s  %s" % (width, "", "missing: " + shown_path(f["path"], folder)))
    print()
    if r["ready"]:
        print("  Ready to render.")
    else:
        print("  Not ready:")
        for problem in r["problems"]:
            print("  - " + problem)
    for note in r["notes"]:
        print("  Note: " + note)


def fail(error):
    print("qubera-render: %s" % error, file=sys.stderr)
    return 2


def cmd_check(args):
    status = 0
    for path in args.scenes:
        try:
            with tempfile.TemporaryDirectory(prefix="qubera-render-") as tmp:
                info = probe_check(path, args, tmp)
        except apps.AppError as error:  # go on with the next scene
            status = fail("%s: %s" % (path, error))
            continue
        if args.json:
            print(json.dumps(info), flush=True)
        else:
            print(path)
            print_check(info)
            print(flush=True)
        if not info["review"]["ready"]:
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
    app = apps.app_for(path)
    if os.path.realpath(args.out) == os.path.realpath(os.path.dirname(os.path.abspath(path))):
        raise apps.AppError("--out must be another folder than the scene's own folder")
    out_dir = output_folder(args.out)
    with tempfile.TemporaryDirectory(prefix="qubera-render-") as tmp:
        result = os.path.join(tmp, "pack.json")
        if app == "blender":
            info = apps.run_blender(apps.find_blender(args.blender), path, "blender_pack.py",
                                    {"out_dir": out_dir}, result, timeout=args.timeout)
        else:
            info = apps.run_c4d(apps.find_c4dpy(args.c4dpy), path, "c4d_pack.py",
                                {"out_dir": out_dir}, result, timeout=args.timeout)
            if info["scene_file"] is None:
                raise apps.AppError("Cinema 4D could not save the project into %s" % args.out)
    if app == "blender":
        incomplete = bool(info["not_packed"])
    else:
        incomplete = bool(info["missing"]) or not info["ok"]
    if args.json:
        print(json.dumps(info, indent=1))
        return 1 if incomplete else 0
    if app == "blender":
        print("Packed %d file%s into %s" % (
            len(info["packed_now"]), "" if len(info["packed_now"]) == 1 else "s",
            shown_path(info["scene_file"])))
        outside = info["not_packed"]
        folder = os.path.dirname(os.path.abspath(path))
        for f in outside:
            state = "found" if f["exists"] else "missing"
            print("  not packed (%s, %s): %s" % (f["kind"], state, shown_path(f["path"], folder)))
        return 1 if incomplete else 0
    print("Saved %s with %d file%s" % (
        shown_path(info["scene_file"]), len(info["copied"]),
        "" if len(info["copied"]) == 1 else "s"))
    folder = os.path.dirname(os.path.abspath(path))
    for missing in info["missing"]:
        print("  missing: %s" % shown_path(missing, folder))
    return 1 if incomplete else 0


# Estimate and film -------------------------------------------------------------------------


GOLD = "\x1b[38;5;179m"


def in_color():
    return sys.stdout.isatty() and not os.environ.get("NO_COLOR")


def row(label, text, **options):
    print("%-10s%s" % (label, text), flush=True, **options)


def plural(number, word):
    return "%d %s%s" % (number, word, "" if number == 1 else "s")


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
        self.total, self.done, self.before = total, done, done
        self.started = time.monotonic()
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
            if self.live:
                self.draw()
            else:
                row("Frame", "%s in %.1fs" % (frame, float(seconds)))

    def draw(self):
        passed, new = time.monotonic() - self.started, self.done - self.before
        text = "%d of %d" % (self.done, self.total)
        if self.done == self.total:
            text += " in " + format_duration(passed)
        elif new:
            text += ", about %s to go" % format_duration(passed / new * (self.total - self.done))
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
    return ", ".join(dict.fromkeys(names)) or ("CPU" if device["type"] == "CPU" else device["type"])


def describe_render(path, options, scene):
    size = options.get("resolution") or [
        side * scene.get("percentage", 100) // 100 for side in scene["resolution"]]
    return "%s, %s of %d x %d with %s" % (
        os.path.basename(path), plural(len(options["frames"]), "frame"), size[0], size[1],
        plural(options.get("samples") or scene["cycles"]["samples"], "sample"))


def render_options(args, scene):
    frames = parse_frames(args.frames) if args.frames else list(
        range(scene["frame_start"], scene["frame_end"] + 1, max(1, scene["frame_step"])))
    options = {
        "scene": scene["name"],
        "frames": frames,
        "device": args.device,
        "threads": args.threads,
        "format": "OPEN_EXR" if getattr(args, "format", "png") == "exr" else "PNG",
    }
    if args.resolution:
        options["resolution"] = list(parse_resolution(args.resolution))
    if args.samples:
        options["samples"] = args.samples
    return options


def ready_for_render(path, args, tmp, allow_missing=False):
    if apps.app_for(path) != "blender":
        raise apps.AppError("rendering and estimates need a Blender scene with Cycles")
    info = probe_check(path, args, tmp)
    problems = [text for kind, text in find_problems(info).items()
                if not (allow_missing and kind == "files")]
    if problems:
        raise apps.AppError("the scene is not ready: " + "; ".join(problems))
    return info


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def fingerprint(info, options):
    """The same for the same scene with the same files and settings, and different otherwise."""
    parts = [sha256(info["file"]), info["app_version"]]
    parts += [options.get(key) for key in ("scene", "resolution", "samples", "format")]
    for file in info["files"]:
        if os.path.isfile(file["path"]):
            about = os.stat(file["path"])
            parts.append([file["path"], about.st_size, about.st_mtime_ns])
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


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
        return [frame for frame in earlier["frames"] if frame["frame"] in wanted and unchanged(frame)]
    except (OSError, ValueError, KeyError, TypeError):  # no manifest, or not one of ours
        return []


def cmd_film(args):
    with tempfile.TemporaryDirectory(prefix="qubera-render-") as tmp:
        info = ready_for_render(args.scene, args, tmp, args.allow_missing)
        options = render_options(args, active_scene(info))
        folder = options["out_dir"] = output_folder(args.out)
        manifest = os.path.join(folder, "manifest.json")
        mark = fingerprint(info, options)
        finished = finished_frames(manifest, mark, set(options["frames"]))
        options.update(finished=finished, fingerprint=mark, tool="qubera-render " + __version__)
        progress = None
        if not args.json:
            row("Scene", describe_render(args.scene, options, active_scene(info)))
            if finished:
                row("Finished", plural(len(finished), "frame") + " from the last time")
            progress = Progress(len(options["frames"]), len(finished))
        blender = apps.find_blender(args.blender)
        try:
            made = apps.run_blender(blender, args.scene, "blender_render.py", options, manifest,
                                    on_line=progress, timeout=args.timeout)
        finally:
            if progress:
                progress.stop()
            if finished and not os.path.exists(manifest):  # it stopped before it began
                apps.write_json(manifest, {"fingerprint": mark, "frames": finished})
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


def estimate_from(times, frame_count, price_per_hour=None):
    """The first frame as measured (it also loads the scene), the others at the mean of the
    later test frames."""
    first = times[0]
    later = times[1:] or times
    per_frame = sum(later) / len(later)
    total = first + per_frame * (frame_count - 1)
    result = {
        "test_frames": len(times),
        "first_frame": round(first, 3),
        "seconds_per_frame": round(per_frame, 3),
        "frames": frame_count,
        "total_seconds": round(total, 1),
        "hours": round(total / 3600, 4),
    }
    if price_per_hour is not None:
        result["price_per_hour"] = price_per_hour
        result["cost"] = round(total / 3600 * price_per_hour, 4)
    return result


def cmd_estimate(args):
    with tempfile.TemporaryDirectory(prefix="qubera-render-") as tmp:
        info = ready_for_render(args.scene, args, tmp)
        options = render_options(args, active_scene(info))
        if not args.json:
            row("Scene", describe_render(args.scene, options, active_scene(info)))
        frames = options["frames"]
        options["frames"] = spread(frames, args.test_frames)
        options["out_dir"] = os.path.join(tmp, "frames")
        progress = None if args.json else Progress(len(options["frames"]))
        try:
            made = apps.run_blender(apps.find_blender(args.blender), args.scene,
                                    "blender_render.py", options,
                                    os.path.join(tmp, "manifest.json"),
                                    on_line=progress, timeout=args.timeout)
        finally:
            if progress:
                progress.stop()
    if made.get("error"):
        raise apps.AppError(made["error"])
    result = estimate_from([f["seconds"] for f in made["frames"]], len(frames),
                           args.price_per_hour)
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
    if "cost" in result:
        cost = "%.2f" % result["cost"] if result["cost"] >= 0.01 else "less than 0.01"
        row("Cost", "%s at %g an hour" % (cost, args.price_per_hour))
    return 0


# Example -----------------------------------------------------------------------------------


def cmd_example(args):
    if apps.app_for(args.out) != "blender":
        raise apps.AppError("the name of the scene ends in .blend")
    output_folder(os.path.dirname(os.path.abspath(args.out)))
    settings = ["--frames", str(args.frames), "--samples", str(args.samples),
                "--resolution", "%dx%d" % parse_resolution(args.resolution),
                "--engine", args.engine] + ["--missing"] * args.missing
    apps.make_example(apps.find_blender(args.blender), args.out, settings, args.timeout)
    print("Saved %s, a gold teapot that turns around in %s" % (
        shown_path(args.out), plural(args.frames, "frame")))
    return 0


# Engines -----------------------------------------------------------------------------------


def cmd_engines(args):
    rows = []
    for engine in ENGINES.values():
        blender = sorted(k for k, v in BLENDER_IDS.items() if v == engine.key)
        c4d = sorted(str(k) for k, v in C4D_IDS.items() if v == engine.key)
        rows.append({"engine": engine.name, "maker": engine.maker, "blender_ids": blender,
                     "c4d_ids": c4d, "renders": engine.renders})
    if args.json:
        print(json.dumps(rows, indent=1))
        return 0
    table = [("Engine", "Maker", "Blender id", "Cinema 4D id", "On Qubera")]
    for row in rows:
        table.append((row["engine"], row["maker"], ", ".join(row["blender_ids"]) or "-",
                      ", ".join(row["c4d_ids"]) or "-",
                      "yes" if row["renders"] else "-"))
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
        p.add_argument("--blender", metavar="PATH", help="the Blender to use")
        p.add_argument("--timeout", type=number(int, 1), metavar="SECONDS",
                       help="stop the app when one run takes longer than this")

    def common(p):
        blender(p)
        p.add_argument("--json", action="store_true", help="print the result as JSON")

    def cinema4d(p):
        p.add_argument("--c4dpy", metavar="PATH", help="the c4dpy of Cinema 4D to use")

    def render_settings(p):
        p.add_argument("--frames", help="frames to render, like 1-48 or 1,5,10-20 "
                       "(default: the scene's own)")
        p.add_argument("--resolution", help="720, 1080, 1440, 2160 or WIDTHxHEIGHT "
                       "(default: the scene's own)")
        p.add_argument("--samples", type=number(int, 1),
                       help="Cycles samples (default: the scene's own)")
        p.add_argument("--device", choices=("auto", "cpu", "gpu"), default="auto",
                       help="auto takes a GPU when Cycles finds one (default: auto)")
        p.add_argument("--threads", type=number(int, 0), default=0, help="CPU threads, 0 for all")

    p = sub.add_parser("example", help="make a scene to try: a gold teapot that turns around")
    p.add_argument("out", metavar="SCENE", help="where to save it, like teapot.blend")
    p.add_argument("--frames", type=number(int, 1), default=24, help="default: 24")
    p.add_argument("--resolution", default="640x360", help="default: 640x360")
    p.add_argument("--samples", type=number(int, 1), default=32, help="default: 32")
    p.add_argument("--engine", default="CYCLES", help="save it for another engine, like eevee")
    p.add_argument("--missing", action="store_true", help="also use a picture that does not exist")
    blender(p)
    p.set_defaults(func=cmd_example)

    p = sub.add_parser("check", help="read a scene, and say whether it is ready")
    p.add_argument("scenes", nargs="+", metavar="SCENE")
    common(p)
    cinema4d(p)
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("estimate", help="time a few frames, and work out the whole film")
    p.add_argument("scene", metavar="SCENE")
    render_settings(p)
    p.add_argument("--test-frames", type=number(int, 1), default=3, metavar="N",
                   help="frames to render for the measurement (default: 3)")
    p.add_argument("--price-per-hour", type=number(float, 0), metavar="AMOUNT",
                   help="what an hour of this computer costs, to work out the cost too")
    common(p)
    p.set_defaults(func=cmd_estimate)

    p = sub.add_parser("film", help="render the frames, and join them to one film")
    p.add_argument("scene", metavar="SCENE")
    p.add_argument("--out", required=True, metavar="FOLDER",
                   help="folder for the frames and the film")
    render_settings(p)
    p.add_argument("--format", choices=("png", "exr"), default="png",
                   help="exr gives frames only (default: png)")
    p.add_argument("--allow-missing", action="store_true",
                   help="render even when files are missing")
    common(p)
    p.set_defaults(func=cmd_film)

    p = sub.add_parser("pack", help="put a scene and the files it uses together")
    p.add_argument("scene", metavar="SCENE")
    p.add_argument("--out", required=True, metavar="FOLDER", help="folder for the packed scene")
    common(p)
    cinema4d(p)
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
