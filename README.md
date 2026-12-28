# Render

Render films on the command line, from Blender scenes and from the USD and FBX files of Maya, Houdini, 3ds Max, Unreal and other 3D programs. Check your scene first, see how long the film takes, and continue from the last finished frame after a stop.

![Gold teapot that turns around once](.github/images/teapot.webp)

You need git, [Python](https://www.python.org/downloads/) 3.9 or newer, and [Blender](https://www.blender.org/download/) 5.2 or newer, which does the rendering. All three are free. On Windows, use `python` instead of `python3`.

These lines get the tool, make a scene with the Utah teapot, and render it:

```sh
git clone https://github.com/quberanetwork/render
cd render
python3 render example teapot.blend
python3 render film teapot.blend --out teapot
```

```console
$ python3 render film teapot.blend --out teapot
Scene     teapot.blend, 24 frames of 640 x 360 with 32 samples
Machine   Apple M5 Ultra with Blender 5.2.3
Frames    ━━━━━━━━━━━━━━━━━━━━  24 of 24
Film      teapot/film.mp4
```

The folder also has every frame as a PNG. After a stop, run the same command again: it keeps the finished frames and renders the rest. Give every film a folder of its own.

For a Blender scene of your own, choose Cycles as the engine in Render Properties.

<h2></h2>

### Scenes from other programs

Export your scene as USD or FBX, with its animation, cameras, lights and textures. Then render that file. You can drag it into the terminal to fill in its path:

```sh
python3 render film robot.usd --out robot
```

| Program | How to export the scene |
| :-- | :-- |
| Maya | **File > Export All**, with `USD Export` or `FBX export` as the file type |
| 3ds Max | **File > Export > Export**, with `USD` or `FBX` as the file type |
| Houdini | **File > Export > Filmbox FBX**, or a USD node in the output network |
| Unreal | Open the Level Sequence, and choose **Export** in the General Options of Sequencer |

| File | What comes along |
| :-- | :-- |
| `.usd` `.usda` `.usdc` `.usdz` | Shapes, animation, skeletons, cameras, lights, materials, textures, smoke and fire |
| `.glb` `.gltf` | Shapes, animation, skeletons, cameras, lights, materials and textures |
| `.fbx` | Shapes, animation, skeletons, cameras, lights, colors and textures |
| `.abc` | Shapes and cameras with all their movement, like cloth and water |
| `.obj` `.ply` `.stl` | A model that stands still |

A model on its own gets a camera that shows all of it, and soft studio light.

<h2></h2>

### Check a scene

`check` shows what is in a scene, what the tool adds, and what to fix before you render:

```console
$ python3 render example teapot.glb
Saved teapot.glb, a gold teapot that turns around in 24 frames
$ python3 render check teapot.glb
teapot.glb
  Scene       teapot.glb (glTF from Blender 5.2, opened with Blender 5.2.3 LTS)
  Contents    2 shapes, 2 materials, 1 texture, 1 camera
  Size        40 x 40 x 3.15 m
  Engine      Cycles (Blender)
  Frames      1-24, 24 frames at 24 fps
  Resolution  1920 x 1080
  Samples     256, adaptive (noise threshold 0.02), denoised
  Camera      Camera
  Files       everything is inside
  Added       soft light from a studio

  Ready to render.
```

It names every missing texture, and the [render engine](docs/engine-ids.md) of a Blender scene.

<h2></h2>

### Time a film

`estimate` renders the first, the middle and the last frame to work out the total time:

```console
$ python3 render estimate teapot.blend
Scene     teapot.blend, 24 frames of 640 x 360 with 32 samples
Machine   Apple M5 Max with Blender 5.2.3
Frames    ━━━━━━━━━━━━━━━━━━━━  3 of 3 in 4s
Time      0.87s for each frame, and 1.29s for the first one
Film      about 21s for 24 frames
```

<h2></h2>

### Choose what to render

`film` and `estimate` take the settings of the scene. These options change them for one render. `python3 render film --help` shows every option:

| Option | What it does |
| :-- | :-- |
| `--frames 1-48` | Part of the film, or a few frames: `1,5,10-20`. One frame gives a picture |
| `--resolution 1080` | `720`, `1080`, `1440` or `2160` for widescreen, or a width and height, like `1080x1920` |
| `--samples 256` | More samples give a cleaner picture, and take longer |
| `--camera Side` | Another camera, by its name. `new` shows the whole model in a file from another program |
| `--animation Walk` | Another animation in an FBX or glTF file, by its name |
| `--format exr` | `film` saves 16-bit EXR frames for compositing |
| `--replace` | `film` clears an earlier render out of the folder first |

<h2></h2>

### Put a scene in one file

`pack` saves a copy of your scene as one `.blend`, with its textures, fonts and sounds inside:

```console
$ python3 render pack teapot.glb --out from-gltf
Packed teapot.glb into from-gltf/teapot.blend
  added: soft light from a studio
```

In a Blender scene, image sequences, movies, volumes and caches stay where they are, and `pack` lists them.

<h2></h2>

### On a server

The [Dockerfile](Dockerfile) puts Blender 5.2 LTS and this tool in one image, for Linux on x86-64. Its first lines show how to build and run it.

With `--json`, `check`, `estimate`, `film` and `pack` print JSON. `check` ends with exit code 0 when every scene is ready. `film` saves the time and the SHA-256 of every frame in `manifest.json`.

`pip install .` adds the tool as the command `qubera-render`.

<h2></h2>

### On Qubera

[Qubera](https://qubera.network) is a decentralized compute network that renders Blender scenes with Cycles. It takes one `.blend` file of up to 2 GB, saved with Blender 5.2 or older. `pack` with Blender 5.2 makes that file from every format on this page. If you also have a newer Blender, add `--blender` and the path of 5.2. `check --qubera` tells you when the file is ready to send.

<h2></h2>

### License

© 2026 Qubera. Licensed under the [GNU General Public License](LICENSE), version 3 or later.
