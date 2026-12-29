# SPDX-FileCopyrightText: 2026 Qubera
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The render engines this tool recognizes, and the one that Qubera renders with.

A Blender scene names its engine by an id (`scene.render.engine`). The table below maps those ids to
engines; docs/engine-ids.md has the source of every id. An id that is not in the table is still
reported, with its raw value, as an unknown engine.
"""

from dataclasses import dataclass

__all__ = ["Engine", "ENGINES", "BLENDER_IDS", "engine_for", "QUBERA_BLENDER", "QUBERA_FRAMES",
           "QUBERA_GB"]

# Qubera renders with this Blender, and it is the one in the Dockerfile. It opens scenes that were
# saved with this version or an older one.
QUBERA_BLENDER = (5, 2)
QUBERA_GB = 2  # the largest .blend file it takes, with 2**30 bytes in a GB
QUBERA_FRAMES = 1000  # the most frames in one task


@dataclass(frozen=True)
class Engine:
    key: str
    name: str
    maker: str
    renders: bool = False


ENGINES = {
    e.key: e
    for e in (
        Engine("cycles", "Cycles", "Blender", renders=True),
        Engine("eevee", "EEVEE", "Blender"),
        Engine("workbench", "Workbench", "Blender"),
        Engine("hydra-storm", "Hydra Storm", "Blender"),
        Engine("blender-internal", "Blender Internal", "Blender"),
        Engine("blender-game", "Blender Game", "Blender"),
        Engine("octane", "OctaneRender", "OTOY"),
        Engine("arnold", "Arnold", "Autodesk"),
        Engine("vray", "V-Ray", "Chaos"),
        Engine("renderman", "RenderMan", "Pixar"),
        Engine("prorender", "Radeon ProRender", "AMD"),
        Engine("luxcore", "LuxCoreRender", "LuxCoreRender"),
        Engine("appleseed", "appleseed", "appleseed"),
        Engine("mitsuba", "Mitsuba", "Mitsuba"),
        Engine("malt", "Malt", "Malt"),
        Engine("povray", "POV-Ray", "POV-Ray"),
    )
}

# The value of scene.render.engine as it is saved in the .blend file.
BLENDER_IDS = {
    "CYCLES": "cycles",
    "BLENDER_EEVEE": "eevee",
    "BLENDER_EEVEE_NEXT": "eevee",
    "BLENDER_WORKBENCH": "workbench",
    "HYDRA_STORM": "hydra-storm",
    "BLENDER_RENDER": "blender-internal",
    "BLENDER_GAME": "blender-game",
    "octane": "octane",
    "ARNOLD": "arnold",
    "VRAY_RENDER_RT": "vray",
    "PRMAN_RENDER": "renderman",
    "RPR": "prorender",
    "RPRHydraRenderEngine": "prorender",
    "LUXCORE": "luxcore",
    "APPLESEED_RENDER": "appleseed",
    "MITSUBA": "mitsuba",
    "MALT": "malt",
    "POVRAY_RENDER": "povray",
}


def engine_for(engine_id):
    """Return the Engine for an engine id, or an unknown Engine named after the id."""
    key = BLENDER_IDS.get(engine_id)
    if key is not None:
        return ENGINES[key]
    return Engine("unknown", str(engine_id), "")
