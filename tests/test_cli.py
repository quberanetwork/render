# SPDX-FileCopyrightText: 2026 Qubera
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The parts of the tool that need no app: parsing, the engine table and the verdict."""

import contextlib
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from qubera_render import apps, cli
from qubera_render.engines import QUBERA_BLENDER, engine_for

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def scene(**changes):
    data = {
        "name": "Scene",
        "engine_id": "CYCLES",
        "engine_source": "file",
        "frame_start": 1,
        "frame_end": 48,
        "frame_step": 1,
        "frames": 48,
        "fps": 24,
        "resolution": [1920, 1080],
        "percentage": 100,
        "camera": "Camera",
        "output": {"format": "PNG", "video": False},
    }
    data.update(changes)
    return data


def file(name, kind="image", **changes):
    return dict({"kind": kind, "owner": name, "path": "/scenes/" + name, "exists": True,
                 "linked": False}, **changes)


def info(files=(), **changes):
    return {
        "app": "blender",
        "app_version": "5.2.3",
        "saved_with": "5.2",
        "file": "/scenes/shot.blend",
        "file_size": 2 * 2 ** 30,
        "active_scene": "Scene",
        "scenes": [scene(**changes)],
        "files": list(files),
        "packed_files": 0,
    }


class ParseTest(unittest.TestCase):
    def test_frames(self):
        self.assertEqual(cli.parse_frames("1-4"), [1, 2, 3, 4])
        self.assertEqual(cli.parse_frames("1,5,10-12"), [1, 5, 10, 11, 12])
        self.assertEqual(cli.parse_frames("-2-1"), [-2, -1, 0, 1])
        self.assertEqual(cli.parse_frames("7"), [7])
        for bad in ("5-1", "1-200000"):
            with self.subTest(spec=bad), self.assertRaises(ValueError):
                cli.parse_frames(bad)
        for bad in ("", "a-b", "1:20", "1-", "1.5"):
            with self.subTest(spec=bad), self.assertRaisesRegex(ValueError, "write the frames as"):
                cli.parse_frames(bad)

    def test_resolution(self):
        self.assertEqual(cli.parse_resolution("1080"), (1920, 1080))
        self.assertEqual(cli.parse_resolution("1080p"), (1920, 1080))
        self.assertEqual(cli.parse_resolution("4K"), (3840, 2160))
        self.assertEqual(cli.parse_resolution("1280x720"), (1280, 720))
        for bad in ("8x8", "big", "1920*1080"):
            with self.subTest(spec=bad), self.assertRaises(ValueError):
                cli.parse_resolution(bad)

    def test_spread(self):
        frames = list(range(1, 101))
        self.assertEqual(cli.spread(frames, 1), [51])
        self.assertEqual(cli.spread(frames, 2), [1, 100])
        self.assertEqual(cli.spread(frames, 3), [1, 51, 100])
        self.assertEqual(cli.spread([1, 2], 5), [1, 2])

    def test_numbers(self):
        estimate = ["estimate", "a.blend"]
        for bad in (["--test-frames", "0"], ["--samples", "0"], ["--threads", "-1"],
                    ["--timeout", "0"], ["--samples", "1.5"], ["--samples", "many"]):
            with self.subTest(option=bad), self.assertRaises(SystemExit):
                with contextlib.redirect_stderr(io.StringIO()):
                    cli.build_parser().parse_args(estimate + bad)
        args = cli.build_parser().parse_args(estimate + ["--samples", "8"])
        self.assertEqual((args.samples, args.test_frames), (8, 3))

    def test_estimate(self):
        result = cli.estimate_from([20.0, 10.0, 14.0], 241)
        self.assertEqual(result["seconds_per_frame"], 12.0)
        self.assertEqual(result["total_seconds"], 2900.0)
        self.assertEqual(result["hours"], 0.8056)
        self.assertEqual(cli.estimate_from([5.0], 10)["total_seconds"], 50.0)


class ProgressTest(unittest.TestCase):
    def follow(self, terminal, total=4, done=1, seconds=None):
        out = io.StringIO()
        out.isatty = lambda: terminal
        with contextlib.redirect_stdout(out):
            progress = cli.Progress(total, done)
            progress('QR-DEVICE {"type": "METAL", "names": ["Apple M5 Max (GPU - 40 cores)"], '
                     '"blender": "5.2.3"}')
            for number, frame in enumerate(range(done + 1, total + 1)):
                progress("QR-FRAME %d %s" % (frame, seconds[number] if seconds else "1.250"))
        return out.getvalue()

    def test_log(self):
        self.assertEqual(self.follow(terminal=False).splitlines(), [
            "Machine   Apple M5 Max with Blender 5.2.3", "Frame     2 in 1.2s",
            "Frame     3 in 1.2s", "Frame     4 in 1.2s"])

    def test_terminal(self):
        text = re.sub(r"\x1b\[[\d;]*[mK]", "", self.follow(terminal=True))
        last = text.split("\r")
        self.assertEqual(len(last), 4)
        self.assertIn("\u2501" * 5 + "\u2500" * 15 + "  1 of 4", last[0])
        self.assertTrue(last[1].endswith("2 of 4"))
        self.assertTrue(last[2].endswith("3 of 4, about 1s to go"))
        self.assertRegex(last[-1], "^Frames    " + "\u2501" * 20 + "  4 of 4 in 0s\n$")

    def test_the_time_to_go_leaves_out_the_first_frame(self):
        text = self.follow(terminal=True, total=11, done=0, seconds=[60] + [2] * 5 + [5] * 5)
        self.assertIn("2 of 11, about 18s to go", text)
        self.assertIn("6 of 11, about 10s to go", text)

    def test_device(self):
        for names, text in ((["AMD Radeon Pro W7900 (HIP)"] * 2, "AMD Radeon Pro W7900"),
                            ([], "CPU")):
            device = {"type": "CPU", "names": names, "blender": "5.2.6"}
            self.assertEqual(cli.describe_device(device), text + " with Blender 5.2.6")


class EarlierRenderTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="qubera-render-test-")
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.frame = {"frame": 1, "file": "frame_0001.png", "sha256": cli.sha256(__file__)}
        shutil.copy(__file__, os.path.join(self.dir, self.frame["file"]))

    def test_frames_that_are_still_the_same_count(self):
        frame = self.frame
        self.assertIsNone(cli.read_manifest(self.dir))
        for text, found in (
                ({"fingerprint": "a", "frames": [frame]}, [frame]),
                ({"fingerprint": "a", "frames": [], "other_frames": [frame]}, [frame]),
                ({"fingerprint": "a", "frames": [dict(frame, sha256="0")]}, []),
                ({"fingerprint": "a", "frames": [dict(frame, file="frame_0002.png")]}, []),
                ({"fingerprint": "a", "frames": [dict(frame, file="../frame_0001.png")]}, []),
                ({"fingerprint": "a", "frames": [{"frame": 1}]}, []),
                ({"fingerprint": "a"}, []), ({"frames": [frame]}, []), ([], []), (None, [])):
            with self.subTest(text=text):
                apps.write_json(os.path.join(self.dir, "manifest.json"), text)
                self.assertEqual(cli.finished_frames(self.dir, cli.read_manifest(self.dir)), found)

    def test_another_render_is_safe(self):
        earlier = {"fingerprint": "a", "scene_file": "robot.usd", "resolution": [1920, 1080],
                   "samples": 256, "frames": [self.frame]}
        for name in ("film.mp4", "manifest.json", "notes.txt"):
            apps.write_json(os.path.join(self.dir, name), {})
        with self.assertRaisesRegex(
                apps.AppError, r"already has 1 frame of robot\.usd at 1920 x 1080 with 256 "
                "samples, and this render is different. Choose another folder, or add --replace to "
                "delete it first"):
            cli.make_room(self.dir, earlier, replace=False)
        self.assertEqual(len(os.listdir(self.dir)), 4)
        cli.make_room(self.dir, earlier, replace=True)
        self.assertEqual(os.listdir(self.dir), ["notes.txt"])
        cli.make_room(self.dir, earlier, replace=False)  # there is nothing left to lose


class FingerprintTest(unittest.TestCase):
    def test_a_sequence_counts_as_a_whole(self):
        with tempfile.TemporaryDirectory(prefix="qubera-render-test-") as tmp:
            for name in ("shot.blend", "wall_0001.png", "wall_0002.png", "wall.png"):
                with open(os.path.join(tmp, name), "w") as f:
                    f.write(name)

            def mark(*numbers):
                pictures = [os.path.join(tmp, "wall_%04d.png" % number) for number in numbers]
                files = [file("wall", "image sequence", path=picture) for picture in pictures]
                shot = dict(info(files=files), file=os.path.join(tmp, "shot.blend"))
                return cli.fingerprint(shot, {})

            first = mark(1)
            self.assertEqual(mark(1, 2, 3), first)
            for name, same in (("wall.png", True), ("wall_0002.png", False)):
                with self.subTest(name=name):
                    with open(os.path.join(tmp, name), "a") as f:
                        f.write("changed")
                    self.assertEqual(mark(1) == first, same)


class OutputFolderTest(unittest.TestCase):
    def test_folder(self):
        with tempfile.TemporaryDirectory(prefix="qubera-render-test-") as tmp:
            made = cli.output_folder(os.path.join(tmp, "a", "b"))
            self.assertTrue(os.path.isdir(made))
            a_file = os.path.join(tmp, "file")
            open(a_file, "w").close()
            with self.assertRaisesRegex(apps.AppError, "cannot make the folder"):
                cli.output_folder(os.path.join(a_file, "frames"))

    def test_files_that_are_not_ours(self):
        for name, refused in (("manifest.json", True), ("film.mp4", True), ("frame_0001.png", True),
                              ("frame_-012.exr", True), ("frames.png", False), ("a.blend", False)):
            with self.subTest(name=name):
                with tempfile.TemporaryDirectory(prefix="qubera-render-test-") as tmp:
                    apps.write_json(os.path.join(tmp, name), {"frames": []})
                    with self.assertRaisesRegex(
                            apps.AppError, name + " is already there"
                    ) if refused else contextlib.nullcontext():
                        cli.refuse_other_files(tmp)

    @unittest.skipIf(os.name == "nt" or os.geteuid() == 0, "needs a user that can be refused")
    def test_no_permission(self):
        with tempfile.TemporaryDirectory(prefix="qubera-render-test-") as tmp:
            os.chmod(tmp, 0o500)
            for folder, message in ((tmp, "cannot write to"),
                                    (os.path.join(tmp, "frames"), "cannot make the folder")):
                with self.subTest(folder=folder), self.assertRaisesRegex(apps.AppError, message):
                    cli.output_folder(folder)


class PictureTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="qubera-render-test-")
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name

    def name(self, path="scenes/shot.blend", made=()):
        return os.path.basename(cli.picture_name(path, self.dir, set(made)))

    def test_only_a_picture_of_our_own_is_written_over(self):
        self.assertEqual(self.name(), "shot-picture.png")
        for name, holds in (("shot-picture.png", b"a picture of someone else"),
                            ("shot-picture-2.png", b"\x89PNG" + cli.PICTURE_MARK)):
            with open(os.path.join(self.dir, name), "wb") as f:
                f.write(holds)
            self.assertEqual(self.name(), "shot-picture-2.png")

    def test_two_scenes_with_one_name(self):
        made = set()
        names = [os.path.basename(cli.picture_name(path, self.dir, made))
                 for path in ("day/shot.blend", "night/Shot.usda")]
        self.assertEqual(names, ["shot-picture.png", "Shot-picture-2.png"])

    def test_small_and_quick(self):
        args = cli.build_parser().parse_args(["check", "shot.blend", "--picture"])
        for size, small in (([1920, 1080], [640, 360]), ([1080, 1920], [360, 640]),
                            ([320, 180], [320, 180])):
            shot = info(resolution=size, cycles={"samples": 256})
            with self.subTest(size=size), mock.patch.object(apps, "find_blender"), \
                    mock.patch.object(apps, "run_blender",
                                      side_effect=apps.AppError("it stopped")) as run:
                shot["picture"] = cli.make_picture("shot.blend", args, shot, "", self.dir, set())
                options = run.call_args[0][3]
                self.assertEqual((options["resolution"], options["samples"], options["frames"]),
                                 (small, 32, [1, 25, 48]))
                verdict = cli.review(shot)["review"]
                self.assertEqual((verdict["ready"], verdict["problems"]),
                                 (False, ["the picture was not made: it stopped"]))


class FrameTest(unittest.TestCase):
    def test_frames_where_nothing_moves(self):
        parser, moving = cli.build_parser(), info(frame_start=30, frame_end=54)
        still = info(frame_start=1, frame_end=1)
        for found, frames, near in (
                (moving, "1-20", "30-49"), (moving, "60-99", "30-54"), (moving, "1", None),
                (moving, "1-40", None), (still, "5-9", None)):
            with self.subTest(frames=frames):
                args = parser.parse_args(["film", "robot.fbx", "--out", "x", "--frames", frames])
                source = dict.fromkeys(("format", "program", "program_version", "added", "lost",
                                        "notes"))
                robot = dict(found, source=source)
                if near:
                    with self.assertRaisesRegex(apps.AppError, "runs from frame 30 to 54, so "
                                                "choose frames in there, like --frames " + near):
                        cli.render_options(args, robot)
                else:
                    cli.render_options(args, robot)
                del robot["source"]  # a scene from Blender itself has its own frames
                cli.render_options(args, robot)


class PipeTest(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "Windows says this in another way")
    def test_a_reader_that_stops(self):
        with subprocess.Popen([sys.executable, "-m", "qubera_render", "engines"],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              env=dict(os.environ, PYTHONPATH=ROOT)) as tool:
            tool.stdout.close()
            self.assertEqual(tool.stderr.read(), b"")
        self.assertEqual(tool.returncode, 1)


class NameTest(unittest.TestCase):
    def test_paths_that_go_wrong(self):
        with tempfile.TemporaryDirectory(prefix="qubera-render-test-") as tmp:
            for name in ("robot.jpg", "robot.ma", "robot.xyz", "shot.fbx", "shot.blend"):
                open(os.path.join(tmp, name), "w").close()
            for command, message in (
                    (["check", tmp], "is a folder, so choose the scene in it"),
                    (["check", os.path.join(tmp, "robot.jpg")], "this is a picture, so choose"),
                    (["check", os.path.join(tmp, "robot.ma")],
                     "Save your scene as USD or FBX, then use that file. In Maya: File > "
                     "Export All"),
                    (["check", os.path.join(tmp, "robot.xyz")],
                     "Save your scene as USD or FBX, then use that file.\n"),
                    (["check", os.path.join(tmp, "robot.usd")],
                     "no such file. Drag the file into the terminal to fill in its path"),
                    (["check", os.path.join(tmp, "shot.fbx"), "--textures", "maps"],
                     "--textures maps: no such folder"),
                    (["check", os.path.join(tmp, "shot.blend"), "--textures", tmp],
                     "in Blender, choose File > External Data > Find Missing Files"),
                    (["film", "robot.usd"],
                     "film: error: add --out and a folder, like --out robot"),
                    (["pack", "my", "robot.usd", "--out", tmp], "put quotes around a path")):
                with self.subTest(command=command):
                    err = io.StringIO()
                    with contextlib.redirect_stderr(err), contextlib.suppress(SystemExit):
                        self.assertEqual(cli.main(command), 2)
                    self.assertIn(message, err.getvalue())

    def test_a_scene_with_almost_that_name(self):
        with tempfile.TemporaryDirectory(prefix="qubera-render-test-") as tmp:
            for name in ("robot.usda", "robot.usd.txt"):
                open(os.path.join(tmp, name), "w").close()
            for name, near in (("robot.usd", "robot.usda"), ("castle.usd", None),
                               (os.path.join("gone", "robot.usd"), None)):
                with self.subTest(name=name):
                    self.assertEqual(cli.suggestion(os.path.join(tmp, name)),
                                     ". Did you mean %s?" % os.path.join(tmp, near) if near else "")


class EngineTest(unittest.TestCase):
    def test_known_and_unknown(self):
        self.assertTrue(engine_for("CYCLES").renders)
        self.assertEqual(engine_for("BLENDER_EEVEE_NEXT").name, "EEVEE")
        self.assertEqual(engine_for("octane").maker, "OTOY")
        unknown = engine_for("SOME_ENGINE")
        self.assertEqual((unknown.name, unknown.renders), ("SOME_ENGINE", False))


class ReviewTest(unittest.TestCase):
    def test_ready(self):
        r = cli.review(info())["review"]
        self.assertEqual((r["ready"], r["problems"]), (True, []))
        self.assertEqual((r["ready_for_qubera"], r["problems_for_qubera"]), (True, []))
        self.assertEqual(r["engine"]["name"], "Cycles")

    def test_engine_not_rendered(self):
        r = cli.review(info(engine_id="BLENDER_EEVEE"))["review"]
        self.assertFalse(r["ready"])
        self.assertEqual(r["problems"],
                         ["the scene uses EEVEE, so choose Cycles in Render Properties"])
        r = cli.review(info(engine_id="SOME_ENGINE"))["review"]
        self.assertIn("the unknown engine SOME_ENGINE", r["problems"][0])

    def test_missing_file_and_camera(self):
        files = [file("a.png", exists=False), file("b.png")]
        r = cli.review(info(files=files, camera=None))["review"]
        self.assertEqual(r["problems"], [
            "the scene needs an active camera, so add one, or choose one in Scene Properties",
            "1 file is missing, so put it back"])

    def test_scene_from_a_newer_blender(self):
        data = info()
        data["too_new"] = "the scene was saved with Blender 5.2 and may lose data"
        r = cli.review(data)["review"]
        self.assertEqual((r["problems"], r["problems_for_qubera"]), ([data["too_new"]], []))

    def test_what_fits_on_qubera(self):
        wall = [file("wall_%d.png" % n, "image sequence", owner="wall") for n in (1, 2)]
        for changes, problem in (
                ({"files": [file("a.png")]}, "1 file is outside the .blend, so run pack first"),
                ({"files": [file("a.png"), file("b.ttf", "font")]},
                 "2 files are outside the .blend, so run pack first"),
                ({"files": [file("a.png", linked=True)]},
                 "1 file is used by a linked .blend, so pack that .blend in Blender first"),
                ({"files": wall}, "1 image sequence stays outside the .blend"),
                ({"files": [file("a.vdb", "volume"), file("b.vdb", "volume")]},
                 "2 volumes stay outside the .blend"),
                ({"file_size": 3 * 2 ** 30}, "the .blend is 3 GB, and Qubera takes up to 2 GB"),
                ({"file_size": 2 * 2 ** 30 + 1},
                 "the .blend is 2.1 GB, and Qubera takes up to 2 GB"),
                ({"saved_with": "4.5"}, None),
                ({"saved_with": "6.0"}, "save it with Blender 5.2, the one that Qubera uses")):
            with self.subTest(problem=problem):
                r = cli.review(dict(info(), **changes))["review"]
                self.assertEqual((r["ready"], r["problems"], r["notes"]), (True, [], []))
                self.assertEqual(r["ready_for_qubera"], problem is None)
                self.assertEqual(r["problems_for_qubera"], [problem] if problem else [])

    def test_the_verdict_is_for_here_or_for_qubera(self):
        engine = "the scene uses EEVEE, so choose Cycles in Render Properties"
        outside = "1 file is outside the .blend, so run pack first"
        for data, here, there in (
                (info(), ["Ready to render."], ["Ready to render on Qubera."]),
                (info(files=[file("a.png")]), ["Ready to render."],
                 ["Fix this first:", "- " + outside]),
                (info(files=[file("a.png")], engine_id="BLENDER_EEVEE"),
                 ["Fix this first:", "- " + engine],
                 ["Fix this first:", "- " + engine, "- " + outside]),
                (info(frames=2001), ["Ready to render."], [
                    "Ready to render on Qubera.", "Note: Qubera renders up to 1,000 frames in one "
                    "task, so send this film in 3 parts"])):
            with self.subTest(here=here, there=there):
                self.assertEqual(self.printed(data)[-len(here) - 1:], [""] + here)
                self.assertEqual(self.printed(data, qubera=True)[-len(there) - 1:], [""] + there)

    def test_a_long_list_of_missing_files(self):
        lines = self.printed(info(files=[file("%d.png" % n, exists=False) for n in range(12)]))
        self.assertEqual(sum("missing: " in line for line in lines), 10)
        self.assertIn("and 2 more", lines)

    def test_files(self):
        for files, line in (((), "Files       everything is inside"),
                            ([file("a.png"), file("b.png")], "Files       2 used"),
                            ([file("a.png"), file("b.png", exists=False)],
                             "Files       2 used, 1 missing")):
            with self.subTest(line=line):
                self.assertIn(line, self.printed(info(files=files)))

    def printed(self, data, **options):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli.print_check(cli.review(data), **options)
        return [line.strip() for line in out.getvalue().splitlines()]

    def test_the_dockerfile_has_the_blender_of_qubera(self):
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "Dockerfile")
        if not os.path.exists(path):
            self.skipTest("the image holds no Dockerfile")
        with open(path, encoding="utf-8") as file:
            found = re.search(r"^ARG BLENDER_VERSION=(\d+)\.(\d+)", file.read(), re.M)
        self.assertEqual(tuple(map(int, found.groups())), QUBERA_BLENDER)

    def test_notes(self):
        data = info(percentage=50, output={"format": "FFMPEG", "video": True},
                    engine_source="blender")
        data["scripted_drivers"] = 2
        r = cli.review(data)["review"]
        self.assertTrue(r["ready"])
        self.assertEqual(len(r["notes"]), 4)
        self.assertTrue(any(n.startswith("2 drivers use Python") for n in r["notes"]))

    def test_a_scene_from_another_program(self):
        source = {"format": "USD", "program": "Maya", "program_version": "2025",
                  "added": ["a camera"], "lost": ["picture %d.png" % n for n in range(12)],
                  "notes": ["it has 2 cameras"],
                  "counts": {"meshes": 2, "materials": 1, "images": 0, "cameras": 1, "lights": 3}}
        data = dict(info(files=[file("a.png")]), source=source, file="/scenes/shot.usdz",
                    blend_size=3 * 2 ** 30, file_size=2 ** 20, saved_with="5.3")
        lines = self.printed(data)
        for line in ("Scene       shot.usdz (USD from Maya 2025, opened with Blender 5.2.3)",
                     "Contents    2 shapes, 1 material, 1 camera, 3 lights",
                     "Files       1 used", "Added       a camera", "Left out    picture 0.png",
                     "and 2 more", "Ready to render.", "Note: it has 2 cameras"):
            self.assertIn(line, lines)
        self.assertEqual(data["review"]["problems_for_qubera"], [
            "run pack first, because Qubera renders a .blend file",
            "the .blend is 3 GB, and Qubera takes up to 2 GB",
            "pack it with Blender 5.2, the one that Qubera uses: add --blender and its path"])
        data["files"][0]["exists"] = False
        self.assertIn("- 1 file is missing, so put it next to shot.usdz, or add --textures and its "
                      "folder", self.printed(data))
        source.update(program=None, program_version=None)
        self.assertIn("(USD, opened with Blender 5.2.3)", self.printed(data)[0])


if __name__ == "__main__":
    unittest.main()
