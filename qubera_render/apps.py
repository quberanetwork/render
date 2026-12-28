"""Find Blender and Cinema 4D on this machine and run a probe script inside them."""

import collections
import glob
import json
import os
import shutil
import signal
import subprocess
import sys
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
PROBES = os.path.join(HERE, "probes")

APPS = {".blend": "blender", ".c4d": "c4d"}


class AppError(Exception):
    """An app is missing, or it stopped before it wrote a result."""


def app_for(path):
    ext = os.path.splitext(path)[1].lower()
    if ext not in APPS:
        raise AppError("%s: only .blend (Blender) and .c4d (Cinema 4D) scenes are supported" % path)
    return APPS[ext]


def _runnable(path):
    return bool(path) and os.path.isfile(path) and os.access(path, os.X_OK)


def _find(name, flag, explicit, variable, command, usual_places):
    """The app the user points at, or else the first one found. A wrong path is an error."""
    for source, path in ((flag, explicit), (variable, os.environ.get(variable))):
        if path:
            if not _runnable(path):
                raise AppError("%s: %s is not a program that can run" % (source, path))
            return path
    for path in [shutil.which(command)] + usual_places:
        if _runnable(path):
            return path
    raise AppError("%s was not found: install it, or pass %s PATH, or set %s"
                   % (name, flag, variable))


def _newest_first(*patterns):
    return [path for pattern in patterns for path in sorted(glob.glob(pattern), reverse=True)]


def find_blender(explicit=None):
    if sys.platform == "darwin":
        app = "Blender*.app/Contents/MacOS/Blender"
        places = _newest_first("/Applications/" + app, os.path.expanduser("~/Applications/") + app)
    elif os.name == "nt":
        places = _newest_first(r"C:\Program Files\Blender Foundation\Blender*\blender.exe")
    else:
        places = ["/opt/blender/blender"]
    return _find("Blender", "--blender", explicit, "BLENDER", "blender", places)


def find_c4dpy(explicit=None):
    if sys.platform == "darwin":
        places = _newest_first("/Applications/Maxon Cinema 4D */c4dpy.app/Contents/MacOS/c4dpy")
    elif os.name == "nt":
        places = _newest_first(r"C:\Program Files\Maxon Cinema 4D *\c4dpy.exe")
    else:
        places = []
    return _find("Cinema 4D's c4dpy", "--c4dpy", explicit, "C4DPY", "c4dpy", places)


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
    tail = collections.deque(maxlen=20)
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
            if on_line is not None and line.startswith("QR-"):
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
        raise AppError("the app did not finish within %d second%s"
                       % (timeout, "" if timeout == 1 else "s"))
    return code, "\n  ".join(tail)


def _run_for(result, cmd, on_line=None, timeout=None):
    """Run CMD and return the JSON it wrote to RESULT."""
    if os.path.exists(result):
        os.remove(result)  # the result of an earlier run must not pass for this one
    code, output = _run(cmd, on_line, timeout)
    stopped = "the app stopped (exit code %d)" % code
    if not os.path.isfile(result):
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


def _blender(blender, script, arguments, scene=None):
    """The command that runs SCRIPT in Blender, with add-ons off and the scripts in a scene off."""
    return [
        blender,
        "--background",
        "--factory-startup",
        "-noaudio",
        "--disable-autoexec",
        "--python-exit-code", "3",
        *([scene] if scene else []),
        "--python", script,
        "--", *arguments,
    ]


def run_blender(blender, scene, probe, options, result, on_line=None, timeout=None):
    """Run PROBE in Blender, on SCENE when there is one."""
    if scene:
        scene = os.path.abspath(scene)
        options = dict(options, file=scene)
    cmd = _blender(blender, os.path.join(PROBES, probe), [result, json.dumps(options)], scene)
    return _run_for(result, cmd, on_line, timeout)


def make_example(blender, path, settings, timeout=None):
    """Build the example scene and save it as PATH."""
    path = os.path.abspath(path)
    code, output = _run(_blender(blender, os.path.join(HERE, "teapot.py"), [path] + settings),
                        timeout=timeout)
    if code or not os.path.isfile(path):
        raise AppError("Blender could not make the scene:\n  " + output)


def run_c4d(c4dpy, scene, probe, options, result, timeout=None):
    """Run PROBE in c4dpy on SCENE."""
    options = dict(options, file=os.path.abspath(scene))
    cmd = [c4dpy, os.path.join(PROBES, probe), result, json.dumps(options)]
    return _run_for(result, cmd, None, timeout)
