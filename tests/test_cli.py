"""The parts of the tool that need no app: parsing, the engine table and the verdict."""

import contextlib
import io
import os
import re
import tempfile
import unittest

from qubera_render import apps, cli
from qubera_render.engines import QUBERA_BLENDER, engine_for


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


def info(app="blender", files=(), **changes):
    return {
        "app": app,
        "app_version": "4.5.18",
        "file": "/scenes/shot.blend",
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
        for bad in ("5-1", "", "a-b", "1-200000"):
            with self.subTest(spec=bad), self.assertRaises(ValueError):
                cli.parse_frames(bad)

    def test_resolution(self):
        self.assertEqual(cli.parse_resolution("1080"), (1920, 1080))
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
                    ["--timeout", "0"], ["--price-per-hour", "nan"], ["--samples", "many"]):
            with self.subTest(option=bad), self.assertRaises(SystemExit):
                with contextlib.redirect_stderr(io.StringIO()):
                    cli.build_parser().parse_args(estimate + bad)
        args = cli.build_parser().parse_args(estimate + ["--price-per-hour", "0.5"])
        self.assertEqual((args.price_per_hour, args.test_frames), (0.5, 3))

    def test_estimate(self):
        result = cli.estimate_from([20.0, 10.0, 14.0], 241, price_per_hour=3.0)
        self.assertEqual(result["seconds_per_frame"], 12.0)
        self.assertEqual(result["total_seconds"], 2900.0)
        self.assertEqual(result["hours"], 0.8056)
        self.assertEqual(result["cost"], 2.4167)
        self.assertEqual(cli.estimate_from([5.0], 10)["total_seconds"], 50.0)


class ProgressTest(unittest.TestCase):
    def follow(self, terminal, total=4, done=1):
        out = io.StringIO()
        out.isatty = lambda: terminal
        with contextlib.redirect_stdout(out):
            progress = cli.Progress(total, done)
            progress('QR-DEVICE {"type": "METAL", "names": ["Apple M5 Max (GPU - 40 cores)"]}')
            for frame in range(done + 1, total + 1):
                progress("QR-FRAME %d 1.250" % frame)
        return out.getvalue()

    def test_log(self):
        self.assertEqual(self.follow(terminal=False).splitlines(), [
            "Machine   Apple M5 Max", "Frame     2 in 1.2s", "Frame     3 in 1.2s",
            "Frame     4 in 1.2s"])

    def test_terminal(self):
        text = re.sub(r"\x1b\[[\d;]*[mK]", "", self.follow(terminal=True))
        last = text.split("\r")
        self.assertEqual(len(last), 4)
        self.assertIn("\u2501" * 5 + "\u2500" * 15 + "  1 of 4", last[0])
        self.assertRegex(last[1], "2 of 4, about 0s to go")
        self.assertRegex(last[-1], "^Frames    " + "\u2501" * 20 + "  4 of 4 in 0s\n$")


class FinishedTest(unittest.TestCase):
    def test_only_a_manifest_of_the_same_render_counts(self):
        with tempfile.TemporaryDirectory(prefix="qubera-render-test-") as tmp:
            manifest = os.path.join(tmp, "manifest.json")
            self.assertEqual(cli.finished_frames(manifest, "a", {1}), [])
            frame = {"frame": 1, "file": "frame_0001.png", "sha256": cli.sha256(__file__)}
            with open(__file__, "rb") as f, open(os.path.join(tmp, frame["file"]), "wb") as to:
                to.write(f.read())
            for text, mark, wanted, found in (
                    ({"fingerprint": "a", "frames": [frame]}, "a", {1, 2}, [frame]),
                    ({"fingerprint": "a", "frames": [frame]}, "a", {2}, []),
                    ({"fingerprint": "a", "frames": [frame]}, "b", {1}, []),
                    ({"fingerprint": "a", "frames": [dict(frame, sha256="0")]}, "a", {1}, []),
                    ({"fingerprint": "a", "frames": [{"frame": 1}]}, "a", {1}, []),
                    ({"fingerprint": "a"}, "a", {1}, []), ([], "a", {1}, []), (None, "a", {1}, [])):
                with self.subTest(text=text, mark=mark, wanted=wanted):
                    apps.write_json(manifest, text)
                    self.assertEqual(cli.finished_frames(manifest, mark, wanted), found)


class OutputFolderTest(unittest.TestCase):
    def test_folder(self):
        with tempfile.TemporaryDirectory(prefix="qubera-render-test-") as tmp:
            made = cli.output_folder(os.path.join(tmp, "a", "b"))
            self.assertTrue(os.path.isdir(made))
            a_file = os.path.join(tmp, "file")
            open(a_file, "w").close()
            with self.assertRaisesRegex(apps.AppError, "cannot make the folder"):
                cli.output_folder(os.path.join(a_file, "frames"))

    @unittest.skipIf(os.name == "nt" or os.geteuid() == 0, "needs a user that can be refused")
    def test_no_permission(self):
        with tempfile.TemporaryDirectory(prefix="qubera-render-test-") as tmp:
            os.chmod(tmp, 0o500)
            for folder, message in ((tmp, "cannot write to"),
                                    (os.path.join(tmp, "frames"), "cannot make the folder")):
                with self.subTest(folder=folder), self.assertRaisesRegex(apps.AppError, message):
                    cli.output_folder(folder)


class EngineTest(unittest.TestCase):
    def test_known_and_unknown(self):
        self.assertTrue(engine_for("blender", "CYCLES").renders)
        self.assertEqual(engine_for("blender", "BLENDER_EEVEE_NEXT").name, "EEVEE")
        self.assertEqual(engine_for("c4d", 1036219).name, "Redshift")
        self.assertEqual(engine_for("c4d", "1029525").name, "OctaneRender")
        self.assertEqual(engine_for("blender", "octane").maker, "OTOY")
        unknown = engine_for("blender", "SOME_ENGINE")
        self.assertEqual((unknown.name, unknown.renders), ("SOME_ENGINE", False))


class ReviewTest(unittest.TestCase):
    def test_ready(self):
        r = cli.review(info())["review"]
        self.assertTrue(r["ready"])
        self.assertEqual(r["engine"]["name"], "Cycles")

    def test_engine_not_rendered(self):
        r = cli.review(info(engine_id="BLENDER_EEVEE"))["review"]
        self.assertFalse(r["ready"])
        self.assertEqual(r["problems"],
                         ["the scene uses EEVEE, so choose Cycles in Render Properties"])
        r = cli.review(info(engine_id="SOME_ENGINE"))["review"]
        self.assertIn("the unknown engine SOME_ENGINE", r["problems"][0])

    def test_missing_file_and_camera(self):
        files = [{"kind": "image", "path": "/t/a.png", "exists": False},
                 {"kind": "image", "path": "/t/b.png", "exists": True}]
        r = cli.review(info(files=files, camera=None))["review"]
        self.assertEqual(r["problems"], ["the scene has no active camera", "1 file missing"])

    def test_scene_from_a_newer_blender(self):
        data = info()
        data["too_new"] = "the scene was saved with Blender 5.2 and may lose data"
        self.assertEqual(cli.review(data)["review"]["problems"], [data["too_new"]])

    def test_scene_that_is_too_new_for_qubera(self):
        data = info()
        for saved, ready in (("4.5", True), ("5.2", True), ("5.3", False), ("6.0", False)):
            with self.subTest(saved=saved):
                data["saved_with"] = saved
                r = cli.review(data)["review"]
                self.assertEqual((r["ready"], r["ready_for_qubera"]), (True, ready))
        self.assertEqual(r["notes"], [
            "the scene was saved with Blender 6.0, and Qubera renders with 5.2"])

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

    def test_cinema4d(self):
        r = cli.review(info(app="c4d", engine_id=1036219, camera="editor camera"))["review"]
        self.assertEqual(r["engine"]["name"], "Redshift")
        self.assertEqual(r["problems"], [
            "the scene uses Redshift, and Qubera renders Blender scenes with Cycles"])


if __name__ == "__main__":
    unittest.main()
