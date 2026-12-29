# SPDX-FileCopyrightText: 2026 Qubera
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Find Blender on this machine and run a script inside it."""

import collections
import glob
import json
import os
import plistlib
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
PROBES = os.path.join(HERE, "probes")
OLDEST = (5, 2)  # the first Blender that this tool works with

# What a scene file is, by its ending. The ones that are not from Blender become a .blend first.
KINDS = {
    ".blend": "Blender",
    ".usd": "USD", ".usda": "USD", ".usdc": "USD", ".usdz": "USD",
    ".fbx": "FBX",
    ".glb": "glTF", ".gltf": "glTF",
    ".abc": "Alembic",
    ".obj": "OBJ", ".ply": "PLY", ".stl": "STL",
}


PICTURES = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".tif", ".tiff", ".exr", ".hdr", ".mp4",
            ".mov")

# Where another program saves a USD or an FBX. The README has the same menus.
MENUS = {
    ".ma": "In Maya: File > Export All", ".mb": "In Maya: File > Export All",
    ".max": "In 3ds Max: File > Export > Export",
    ".hip": "In Houdini: File > Export > Filmbox FBX",
    ".hiplc": "In Houdini: File > Export > Filmbox FBX",
    ".hipnc": "In Houdini: File > Export > Filmbox FBX",
}


class AppError(Exception):
    """Blender is missing, or it stopped before it wrote a result."""


def kind_of(path):
    end = os.path.splitext(path)[1].lower()
    kind = KINDS.get(end)
    if end in PICTURES:
        raise AppError("this is a picture, so choose the 3D scene")
    if kind is None:
        raise AppError(" ".join(filter(None, (
            "Save your scene as USD or FBX, then use that file.", MENUS.get(end)))))
    return kind


def _runnable(path):
    return bool(path) and os.path.isfile(path) and os.access(path, os.X_OK)


def _version_of(program):
    """[5, 2, 3]. A Mac keeps it in the app, and on Windows it is in the name of the folder."""
    folder = os.path.dirname(program)
    try:
        with open(os.path.join(os.path.dirname(folder), "Info.plist"), "rb") as f:
            text = plistlib.load(f)["CFBundleShortVersionString"]
    except (OSError, KeyError, ValueError, plistlib.InvalidFileException):
        text = os.path.basename(folder)
    return [int(part) for part in re.findall(r"\d+", text)]


def _newest_first(*patterns):
    found = [path for pattern in patterns for path in glob.glob(pattern)]
    return sorted(found, key=_version_of, reverse=True)


def find_blender(explicit=None):
    """The Blender that the user points at, or else the newest one. A wrong path is an error."""
    for source, path in (("--blender", explicit), ("BLENDER", os.environ.get("BLENDER"))):
        if path:
            inside = glob.glob(os.path.join(glob.escape(path), "Contents", "MacOS", "*"))
            path = inside[0] if inside else path  # an app on a Mac is a folder around the program
            if not _runnable(path):
                raise AppError("%s: %s is not a program that can run, so give the path of Blender "
                               "itself" % (source, path))
            return path
    if sys.platform == "darwin":
        app = "Blender*.app/Contents/MacOS/Blender"
        places = _newest_first("/Applications/" + app, os.path.expanduser("~/Applications/") + app)
    elif os.name == "nt":
        places = _newest_first(r"C:\Program Files\Blender Foundation\Blender*\blender.exe")
    else:
        places = ["/opt/blender/blender"]
    for path in [shutil.which("blender")] + places:
        if _runnable(path):
            return path
    raise AppError("Blender was not found: get it from https://www.blender.org/download/, or add "
                   "--blender and its path")


def _kill(proc):
    """Stop the app and everything it started."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (AttributeError, OSError):  # Windows has no process groups; or it is already gone
        proc.kill()


def write_json(path, data):
    """Write the whole file or nothing: a computer that stops halfway leaves the old one."""
    with open(path + ".part", "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    os.replace(path + ".part", path)


def _run(cmd, on_line=None, timeout=None):
    """Run CMD until it ends. Return its exit code and the last lines it printed."""
    tail, old = collections.deque(maxlen=20), None
    proc = subprocess.Popen(
        cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, errors="replace", start_new_session=True,
    )
    late = threading.Event()

    def stop_late():
        late.set()
        _kill(proc)

    timer = threading.Timer(timeout, stop_late) if timeout else None
    if timer:
        timer.start()
    try:
        for line in proc.stdout:
            tail.append(line.rstrip())
            if line.startswith("QR-OLD "):
                old = line.split()[1]
            elif on_line is not None and line.startswith("QR-"):
                on_line(line.strip())
        code = proc.wait()
    finally:
        if timer:
            timer.cancel()
        if proc.poll() is None:
            _kill(proc)
            proc.wait()
        proc.stdout.close()
    if late.is_set():
        raise AppError("Blender ran longer than %d second%s, so give --timeout a higher number"
                       % (timeout, "" if timeout == 1 else "s"))
    if old:
        raise AppError("this is Blender %s, so install %d.%d or newer, or add --blender and the "
                       "path of a newer one" % ((old,) + OLDEST))
    return code, "\n  ".join(tail)


def _version(path):
    """Changes when someone writes the file. None when it is not there."""
    try:
        about = os.stat(path)
    except OSError:
        return None
    return about.st_ino, about.st_mtime_ns


def _run_for(result, cmd, on_line=None, timeout=None):
    """Run CMD and return the JSON it wrote to RESULT."""
    earlier = _version(result)  # the result of an earlier run must not pass for this one
    code, output = _run(cmd, on_line, timeout)
    stopped = "Blender stopped (exit code %d)" % code
    if _version(result) in (None, earlier):
        raise AppError("%s before it wrote a result:\n  %s" % (stopped, output))
    with open(result, encoding="utf-8") as f:
        data = json.load(f)
    # A render writes its result after every frame, so an early stop leaves a shorter list.
    done, requested = len(data.get("frames", ())), data.get("frames_requested", 0)
    if "error" not in data and done < requested:
        data["error"] = "%s after %d of %d frames:\n  %s" % (stopped, done, requested, output)
    if "error" in data and not done:
        raise AppError(data["error"])
    return data


def _run_probe(cmd, options, result, on_line=None, timeout=None):
    """Run CMD with the path of RESULT and that of a file with OPTIONS, because those of a long
    film do not fit on a command line."""
    with tempfile.TemporaryDirectory(prefix="qubera-render-") as tmp:
        path = os.path.join(tmp, "options.json")
        write_json(path, options)
        return _run_for(result, cmd + [result, path], on_line, timeout)


def _blender(blender, script, scene=None):
    """The command that runs SCRIPT in Blender: offline, and with add-ons and the scripts in a scene
    off. The arguments of the script come after it. An old Blender says so and stops."""
    old = ("import bpy, os; now = bpy.app.version; now < %r and "
           "(print('QR-OLD %%d.%%d' %% now[:2], flush=True), os._exit(4))" % (OLDEST,))
    return [
        blender,
        "--background",
        "--factory-startup",
        "-noaudio",
        "--offline-mode",
        "--disable-autoexec",
        "--python-exit-code", "3",
        "--python-expr", old,
        *([scene] if scene else []),
        "--python", script,
        "--",
    ]


def run_blender(blender, scene, probe, options, result, on_line=None, timeout=None):
    """Run PROBE in Blender, on SCENE when there is one."""
    if scene:
        scene = os.path.abspath(scene)
        options = dict(options, file=scene)
    cmd = _blender(blender, os.path.join(PROBES, probe), scene)
    return _run_probe(cmd, options, result, on_line, timeout)


def make_example(blender, path, settings, timeout=None):
    """Build the example scene and save it as PATH."""
    path = os.path.abspath(path)
    code, output = _run(_blender(blender, os.path.join(HERE, "teapot.py")) + [path] + settings,
                        timeout=timeout)
    if code or not os.path.isfile(path):
        raise AppError("Blender could not make the scene:\n  " + output)
