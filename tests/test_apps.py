# SPDX-FileCopyrightText: 2026 Qubera
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Running an app: what happens when it hangs, stops early or is not there. Needs no Blender:
small shell commands play the app."""

import json
import os
import plistlib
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
                with self.assertRaisesRegex(apps.AppError, "ran longer than 1 second, so give "
                                            "--timeout a higher number$"):
                    self.run_app(script, timeout=1)
                self.assertLess(time.monotonic() - started, 10)

    def test_an_app_that_stops_before_its_result(self):
        # A result of an earlier run is in the way, and must not be taken for the new one.
        with open(self.result, "w") as f:
            f.write(self.manifest(2, 2))
        with self.assertRaisesRegex(apps.AppError, r"exit code 3\) before it wrote a result:\n  why"):
            self.run_app("echo why; exit 3")
        with open(self.result) as f:
            self.assertEqual(f.read(), self.manifest(2, 2))

    def test_a_render_that_stops_halfway(self):
        data = self.run_app("echo '%s' > \"$1\"; echo why; exit 11" % self.manifest(1, 3))
        self.assertIn("exit code 11) after 1 of 3 frames:\n  why", data["error"])

    def test_the_options_of_a_long_film(self):
        # This Blender gives its options back as the result, and says where it read them.
        blender = os.path.join(os.path.dirname(self.result), "blender")
        with open(blender, "w") as f:
            f.write('#!/bin/sh\nwhile [ "$1" != "--" ]; do shift; done\n'
                    'echo "QR-OPTIONS $3"; cp "$3" "$2"\n')
        os.chmod(blender, 0o700)
        finished = [{"frame": i, "file": "frame_%d.png" % i, "sha256": "0" * 64}
                    for i in range(20000)]
        lines = []
        data = apps.run_blender(blender, None, "blender_render.py", {"finished": finished},
                                self.result, on_line=lines.append)
        self.assertEqual(data, {"finished": finished})
        self.assertFalse(os.path.exists(lines[0].split(" ", 1)[1]))


class FindTest(unittest.TestCase):
    def test_a_wrong_path_is_an_error(self):
        with self.assertRaisesRegex(apps.AppError, "--blender: /no/blender is not"):
            apps.find_blender("/no/blender")
        with mock.patch.dict(os.environ, {"BLENDER": "/no/blender"}):
            with self.assertRaisesRegex(apps.AppError, "BLENDER: /no/blender is not"):
                apps.find_blender()

    def test_an_app_on_a_mac(self):
        with tempfile.TemporaryDirectory(prefix="qubera-render-test-") as tmp:
            app = os.path.join(tmp, "Blender.app")
            with self.assertRaisesRegex(apps.AppError, "Blender.app is not"):
                apps.find_blender(app)
            program = os.path.join(app, "Contents", "MacOS", "Blender")
            os.makedirs(os.path.dirname(program))
            with open(program, "w"):
                os.chmod(program, 0o700)
            self.assertEqual(apps.find_blender(app), program)

    def test_the_newest_blender_comes_first(self):
        with tempfile.TemporaryDirectory(prefix="qubera-render-test-") as tmp:
            for app, version in (("Blender.app", "4.5.1"), ("Blender LTS.app", "5.2.10"),
                                 ("Blender new.app", "5.2.9")):
                inside = os.path.join(tmp, app, "Contents")
                os.makedirs(os.path.join(inside, "MacOS"))
                open(os.path.join(inside, "MacOS", "Blender"), "w").close()
                with open(os.path.join(inside, "Info.plist"), "wb") as f:
                    plistlib.dump({"CFBundleShortVersionString": version}, f)
            for folder in ("Blender 5.2", "Blender 10.1", "Blender 9.4"):
                os.makedirs(os.path.join(tmp, "windows", folder))
                open(os.path.join(tmp, "windows", folder, "blender.exe"), "w").close()
            macs = apps._newest_first(os.path.join(tmp, "*.app", "Contents", "MacOS", "Blender"))
            self.assertEqual([path[len(tmp) + 1:].split(os.sep)[0] for path in macs],
                             ["Blender LTS.app", "Blender new.app", "Blender.app"])
            windows = apps._newest_first(os.path.join(tmp, "windows", "*", "blender.exe"))
            self.assertEqual([os.path.basename(os.path.dirname(path)) for path in windows],
                             ["Blender 10.1", "Blender 9.4", "Blender 5.2"])


class KindTest(unittest.TestCase):
    def test_kinds(self):
        for name, kind in (("a.blend", "Blender"), ("a.b.usdz", "USD"), ("SHOT.FBX", "FBX"),
                           ("a.gltf", "glTF"), ("a.abc", "Alembic")):
            self.assertEqual(apps.kind_of(name), kind)
        for name in ("a.txt", "blend", "a.blend1"):
            with self.subTest(name=name), self.assertRaises(apps.AppError) as caught:
                apps.kind_of(name)
            self.assertEqual(str(caught.exception),
                             "Save your scene as USD or FBX, then use that file.")


if __name__ == "__main__":
    unittest.main()
