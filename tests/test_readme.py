"""Runs the commands of the README in an empty folder, and compares what they print with the page.

The teapot is a small one here, so sizes and samples may differ, and so may times and versions.
"""

import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

from qubera_render import apps, cli
from qubera_render.engines import ENGINES

try:
    import pty
except ImportError:  # Windows has no terminal to borrow
    pty = None
try:
    BLENDER = apps.find_blender()
except apps.AppError:
    BLENDER = None

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
README = os.path.join(ROOT, "README.md")


def in_terminal(command, folder):
    """Run COMMAND in a terminal, and return what is on the screen when it is done."""
    ours, theirs = pty.openpty()
    env = dict(os.environ, BLENDER=BLENDER, PYTHONIOENCODING="utf-8")
    proc = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=theirs, stderr=theirs,
                            cwd=folder, env=env)
    os.close(theirs)
    printed = b""
    while True:
        try:
            more = os.read(ours, 65536)
        except OSError:  # Linux says it this way when the program ends
            break
        if not more:
            break
        printed += more
    proc.wait()
    os.close(ours)
    text = re.sub(r"\x1b\[[\d;]*[mK]", "", printed.decode("utf-8")).replace("\r\n", "\n")
    return "\n".join(line.rpartition("\r")[2] for line in text.split("\n"))


def page():
    with open(README, encoding="utf-8") as f:
        return f.read()


def comparable(text):
    for pattern, stand_in in (
            (r"  - (the scene was saved|pack saves) with Blender .*\n", ""),
            (r"\(Blender .*?, saved with [\d.]+\)", "(Blender)"),
            (r"Blender [\d.]+( LTS)?", "Blender"),
            (r"(?m)^Machine   .*$", "Machine"),
            (r"\d+ x \d+", "SIZE"),
            (r"with \d+ samples?", "with SAMPLES"),
            (r"(\d+m )?\d+(\.\d+)?s\b", "TIME")):
        text = re.sub(pattern, stand_in, text)
    return text.rstrip("\n")


@unittest.skipIf(BLENDER is None or pty is None, "needs Blender and a terminal")
@unittest.skipUnless(os.path.exists(README), "the image holds no README")
class ReadmeTest(unittest.TestCase):
    def test_every_command_prints_what_the_page_shows(self):
        shown = "".join(re.findall(r"```console\n(.*?)```", page(), re.S))
        steps = re.findall(r"^\$ (.*)\n((?:(?!\$ ).*\n)*)", shown, re.M)
        self.assertEqual(len(steps), 8)
        small = ["--resolution", "64x36", "--samples", "1"]
        with tempfile.TemporaryDirectory(prefix="qubera-render-test-") as folder:
            shutil.copytree(ROOT, os.path.join(folder, "render"),
                            ignore=shutil.ignore_patterns(".git", "__pycache__"))
            in_terminal([sys.executable, "render", "example", "teapot.blend"] + small, folder)
            for line, expected in steps:
                with self.subTest(command=line):
                    command = shlex.split(line)
                    self.assertEqual(command[:2], ["python3", "render"])
                    printed = in_terminal([sys.executable] + command[1:], folder)
                    self.assertEqual(comparable(printed), comparable(expected))
            self.assertEqual(sorted(os.listdir(folder)), [
                "draft.blend", "from-gltf", "packed", "render", "teapot", "teapot.blend",
                "teapot.glb", "textures"])


@unittest.skipUnless(os.path.exists(README), "the image holds no README")
class FactsTest(unittest.TestCase):
    def test_film_and_estimate_have_the_options_in_the_table(self):
        rows = re.findall(r"^\| `(--.+?)` \| (.*) \|$", page(), re.M)
        self.assertEqual(len(rows), 7)
        for option, text in rows:
            for command in ("film",) if "Only for `film`" in text else ("film", "estimate"):
                with self.subTest(command=command, option=option):
                    out = ["--out", "frames"] if command == "film" else []
                    cli.build_parser().parse_args([command, "a.blend"] + option.split() + out)

    def test_number_of_engines(self):
        self.assertIn("lists the %d engines it recognizes" % len(ENGINES), page())

    def test_links_to_headings(self):
        text = page()
        headings = {re.sub(r"[^a-z0-9 -]", "", title.lower()).replace(" ", "-")
                    for title in re.findall(r"(?m)^#+ (.+)$", re.sub(r"(?s)```.*?```", "", text))}
        for link in re.findall(r"\]\(#([^)]+)\)", text):
            self.assertIn(link, headings)


if __name__ == "__main__":
    unittest.main()
