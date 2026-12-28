# Engine IDs

Every Blender scene saves the ID of its render engine, in `scene.render.engine`. `check` reads that
ID from the file, so it also recognizes engines that are not on your computer. This page tells where
each ID in [`engines.py`](../qubera_render/engines.py) comes from.

| ID | Engine | Source |
| --- | --- | --- |
| `CYCLES` | Cycles | [source](https://github.com/blender/blender/blob/7db875e12134ee749587bbd4d548fbb97c01ade6/intern/cycles/blender/addon/__init__.py) |
| `BLENDER_EEVEE` | EEVEE | [source](https://github.com/blender/blender/blob/9ab5c215851ae6e8286a298d9038baf6c222dce2/source/blender/draw/engines/eevee/eevee_engine.cc) |
| `BLENDER_EEVEE_NEXT` | EEVEE | [source](https://github.com/blender/blender/blob/d0cbe84903e8550c66247e96f9703f60e4b7c3b7/source/blender/draw/engines/eevee_next/eevee_engine.cc) |
| `BLENDER_WORKBENCH` | Workbench | [source](https://github.com/blender/blender/blob/7db875e12134ee749587bbd4d548fbb97c01ade6/source/blender/draw/engines/workbench/workbench_engine.cc) |
| `HYDRA_STORM` | Hydra Storm | [source](https://github.com/blender/blender/blob/7db875e12134ee749587bbd4d548fbb97c01ade6/scripts/addons_core/hydra_storm/engine.py) |
| `BLENDER_RENDER` | Blender Internal | [source](https://github.com/blender/blender/blob/f4dc9f9d68bddaa206b692e1d077d1a1f2bb1528/source/blender/render/intern/source/external_engine.c) |
| `BLENDER_GAME` | Blender Game | [source](https://github.com/blender/blender/blob/f4dc9f9d68bddaa206b692e1d077d1a1f2bb1528/source/blender/render/intern/source/external_engine.c) |
| `octane` | OctaneRender | [source](https://github.com/OTOY-NZ/OctaneBlender/blob/f0cef0a83b8f4dda7511982b557f822f1c7a907c/blender/intern/octane/blender/addon/__init__.py) |
| `ARNOLD` | Arnold | [source](https://github.com/lunadigital/btoa/blob/26a885e3ba743675767446d4aed74e05edbab019/engine.py) |
| `VRAY_RENDER_RT` | V-Ray | [source](https://github.com/ChaosGroup/vray_for_blender_addon/blob/5103ab911773aa96b9859b09ece09b96f7672df7/python_exporter/engine/render_engine.py) |
| `PRMAN_RENDER` | RenderMan | [source](https://github.com/prman-pixar/RenderManForBlender/blob/a2a2275f014d278a6ca03624ce627d085c2ba5b0/rman_engine.py) |
| `RPR` | Radeon ProRender | [source](https://github.com/GPUOpen-LibrariesAndSDKs/RadeonProRenderBlenderAddon/blob/fe7a104a618442813b681d989a3a3af3537d198f/src/rprblender/__init__.py) |
| `RPRHydraRenderEngine` | Radeon ProRender | [source](https://github.com/GPUOpen-LibrariesAndSDKs/BlenderUSDHydraAddon/blob/3128c2f96a696e253993516cf71632fe0b29256d/src/hydrarpr/engine.py) |
| `LUXCORE` | LuxCoreRender | [source](https://github.com/LuxCoreRender/BlendLuxCore/blob/7c529b8a0f2fa6b53907183304320e0c9af41a0a/engine/base.py) |
| `APPLESEED_RENDER` | appleseed | [source](https://github.com/appleseedhq/blenderseed/blob/e13f09becf396f1691c26a8d0bfff9cc05f75e42/render/__init__.py) |
| `MITSUBA` | Mitsuba | [source](https://github.com/mitsuba-renderer/mitsuba-blender/blob/d3df4467fd55e7ec9f36557cdf9f3ee4502dd348/mitsuba_blender/engine/final.py) |
| `MALT` | Malt | [source](https://github.com/bnpr/Malt/blob/0346b1781b808715db24344674c89d4aaf237091/BlenderMalt/MaltRenderEngine.py) |
| `POVRAY_RENDER` | POV-Ray | [source](https://github.com/blender/blender-addons/blob/e08c38b02564f07eb9f0f01258b513eb0e511e05/render_povray/render_core.py) |
