# SPDX-FileCopyrightText: 2026 Qubera
# SPDX-License-Identifier: AGPL-3.0-or-later

"""How a wheel turns in a film."""

from math import ceil


def shortest_way(turn):
    """How a wheel seems to turn when
    you see only its start and end."""
    return 180 - (180 - turn) % 360


def angles_per_frame(turn):
    """Save at least one per frame, and
    at least one every quarter turn."""
    return max(1, ceil(abs(turn) / 90))


# A windmill, start and end only (°):
# shortest_way(90)    90
# shortest_way(270)  -90, backwards
# shortest_way(360)    0, stands still
# One turn in 300 frames, 1.2° each:
# angles_per_frame(1.2)      1
# 300 * shortest_way(1.2)  360
