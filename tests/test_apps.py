"""Running an app: what happens when it hangs, stops early or is not there. Needs no Blender:
small shell commands play the app."""

import json
import os
import tempfile
import time
import unittest
from unittest import mock

from qubera_render import apps


@unittest.skipIf(os.name == "nt", "the stand-in apps are shell commands")
class RunTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="qubera-render-test-")
        self.addCleanup(tmp.cleanup)
        self.result = os.path.join(tmp.name, "result.json")

    def run_app(self, script, **options):
        return apps._run_for(self.result, ["sh", "-c", script, "app", self.result], **options)

    def manifest(self, done, requested):
        frames = [{"frame": i + 1} for i in range(done)]
        return json.dumps({"frames_requested": requested, "frames": frames})

    def test_result_and_progress(self):
        lines = []
        data = self.run_app("echo noise; echo QR-FRAME 1 0.5; echo '%s' > \"$1\""
                            % self.manifest(1, 1), on_line=lines.append)
        self.assertEqual(lines, ["QR-FRAME 1 0.5"])
        self.assertNotIn("error", data)

    def test_an_app_that_hangs(self):
        # The first one leaves a child behind that keeps the output open.
        for script in ("sleep 60 & wait", "exec sleep 60"):
            with self.subTest(script=script):
                started = time.monotonic()
                with self.assertRaisesRegex(apps.AppError, "within 1 second$"):
                    self.run_app(script, timeout=1)
                self.assertLess(time.monotonic() - started, 10)

    def test_an_app_that_stops_before_its_result(self):
        # A result of an earlier run is in the way, and must not be taken for the new one.
        with open(self.result, "w") as f:
            f.write(self.manifest(2, 2))
        with self.assertRaisesRegex(apps.AppError, r"exit code 3\) before it wrote a result:\n  why"):
            self.run_app("echo why; exit 3")

    def test_a_render_that_stops_halfway(self):
        data = self.run_app("echo '%s' > \"$1\"; echo why; exit 11" % self.manifest(1, 3))
        self.assertIn("exit code 11) after 1 of 3 frames:\n  why", data["error"])


class FindTest(unittest.TestCase):
    def test_a_wrong_path_is_an_error(self):
        with self.assertRaisesRegex(apps.AppError, "--blender: /no/blender is not"):
            apps.find_blender("/no/blender")
        with mock.patch.dict(os.environ, {"C4DPY": "/no/c4dpy"}):
            with self.assertRaisesRegex(apps.AppError, "C4DPY: /no/c4dpy is not"):
                apps.find_c4dpy()


if __name__ == "__main__":
    unittest.main()
