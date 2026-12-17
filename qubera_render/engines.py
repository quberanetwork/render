"""The render engines this tool recognizes, and which of them the Qubera worker renders today.

A scene names its engine by an id: a string in Blender (`scene.render.engine`) and a plugin
number in Cinema 4D (`RDATA_RENDERENGINE`). The tables below map those ids to engines;
docs/engine-ids.md has the source of every id. An id that is not in a table is still reported, with
its raw value, as an unknown engine.
"""

from dataclasses import dataclass

__all__ = ["Engine", "ENGINES", "BLENDER_IDS", "C4D_IDS", "engine_for", "RENDERS_TODAY",
           "WORKER_BLENDER"]

# The Blender in the worker image (see the Dockerfile). It renders scenes up to this version.
WORKER_BLENDER = (5, 2)


@dataclass(frozen=True)
class Engine:
    key: str
    name: str
    maker: str
    renders: bool = False

    def verdict(self):
        if self.renders:
            return "the Qubera worker renders %s scenes" % self.name
        if self.key == "unknown":
            return "the Qubera worker does not know the engine %s" % self.name
        return "the Qubera worker does not render %s scenes yet" % self.name


ENGINES = {
    e.key: e
    for e in (
        Engine("cycles", "Cycles", "Blender", renders=True),
        Engine("eevee", "EEVEE", "Blender"),
        Engine("workbench", "Workbench", "Blender"),
        Engine("hydra-storm", "Hydra Storm", "Blender"),
        Engine("blender-internal", "Blender Internal", "Blender"),
        Engine("blender-game", "Blender Game", "Blender"),
        Engine("c4d-standard", "Cinema 4D Standard", "Maxon"),
        Engine("c4d-physical", "Cinema 4D Physical", "Maxon"),
        Engine("c4d-viewport", "Cinema 4D Viewport", "Maxon"),
        Engine("cineman", "CineMan", "Maxon"),
        Engine("redshift", "Redshift", "Maxon"),
        Engine("octane", "OctaneRender", "OTOY"),
        Engine("arnold", "Arnold", "Autodesk"),
        Engine("vray", "V-Ray", "Chaos"),
        Engine("corona", "Corona", "Chaos"),
        Engine("renderman", "RenderMan", "Pixar"),
        Engine("prorender", "Radeon ProRender", "AMD"),
        Engine("cycles4d", "Cycles 4D", "INSYDIUM"),
        Engine("luxcore", "LuxCoreRender", "LuxCoreRender"),
        Engine("appleseed", "appleseed", "appleseed"),
        Engine("mitsuba", "Mitsuba", "Mitsuba"),
        Engine("malt", "Malt", "Malt"),
        Engine("povray", "POV-Ray", "POV-Ray"),
        Engine("centileo", "CentiLeo", "CentiLeo"),
        Engine("3delight", "3Delight", "3Delight"),
    )
}

RENDERS_TODAY = tuple(e.name for e in ENGINES.values() if e.renders)

# Blender: the value of scene.render.engine as it is saved in the .blend file.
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

# Cinema 4D: the value of RDATA_RENDERENGINE in the active render settings.
C4D_IDS = {
    0: "c4d-standard",
    1023342: "c4d-physical",
    300001061: "c4d-viewport",
    1016630: "cineman",
    1036219: "redshift",
    1029525: "octane",
    1029988: "arnold",
    1053272: "vray",
    1019782: "vray",
    1030480: "corona",
    1037639: "prorender",
    1035287: "cycles4d",
    1036821: "centileo",
    1041226: "3delight",
}


def engine_for(app, engine_id):
    """Return the Engine for an app's engine id, or an unknown Engine named after the id."""
    if app == "blender":
        key = BLENDER_IDS.get(engine_id)
    elif app == "c4d":
        try:
            key = C4D_IDS.get(int(engine_id))
        except (TypeError, ValueError):
            key = None
    else:
        raise ValueError("unknown app: %r" % (app,))
    if key is not None:
        return ENGINES[key]
    return Engine("unknown", str(engine_id), "")
