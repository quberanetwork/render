# SPDX-FileCopyrightText: 2026 Qubera
# SPDX-License-Identifier: AGPL-3.0-or-later

"""How a wheel turns in a film that knows some of its angles, and how many it has to know."""

import re
import unittest

from qubera_render import turns
from qubera_render.turns import angles_per_frame, shortest_way


class TurnsTest(unittest.TestCase):
    def test_only_the_start_and_the_end(self):
        for turn, seen in ((90, 90), (180, 180), (270, -90), (360, 0), (720, 0),
                           (-90, -90), (-270, 90), (-360, 0)):
            with self.subTest(turn=turn):
                self.assertEqual(shortest_way(turn), seen)

    def test_enough_angles_for_the_whole_turn(self):
        for turn, angles in ((0, 1), (1.2, 1), (90, 1), (270, 3), (360, 4), (720, 8), (-720, 8)):
            with self.subTest(turn=turn):
                self.assertEqual(angles_per_frame(turn), angles)
                self.assertAlmostEqual(angles * shortest_way(turn / angles), turn)

    def test_the_numbers_below_the_functions(self):
        with open(turns.__file__, encoding="utf-8") as f:
            lines = re.findall(r"^# (.*\)) +(-?[\d.]+)(?:,|$)", f.read(), re.M)
        self.assertEqual(len(lines), 5)
        for line, result in lines:
            with self.subTest(line=line):
                self.assertAlmostEqual(eval(line, vars(turns)), float(result))


if __name__ == "__main__":
    unittest.main()
