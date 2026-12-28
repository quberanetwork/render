# Render

Render films on the command line, from Blender scenes and from USD and FBX files that you export from Maya, Houdini, 3ds Max, Unreal and other 3D programs. Check your scene first, see how long the render takes, and continue a render that stopped.

![Gold teapot that turns around once](.github/images/teapot.webp)

You need [git](https://git-scm.com/downloads), [Python](https://www.python.org/downloads/) 3.9 or newer, and [Blender](https://www.blender.org/download/) 5.2 or newer, which renders the film with Cycles. On Windows, type `python` where this page says `python3`.

In a terminal, these lines get the tool, make a scene with the Utah teapot, and render it:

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

The folder also has every frame as a PNG. If a render stops, run the same command again: it keeps the finished frames and renders the rest. Give every film its own `--out` folder.

For a Blender scene of your own, choose Cycles as the engine in Render Properties.

<h2></h2>

### Scenes from other programs

Export your scene as USD or FBX, with its animation, cameras, lights and textures. Then render it, with the path of your file in place of `robot.usd`. Drag the file into the terminal to fill in its path:

```sh
python3 render film robot.usd --out robot
```

| Program | How to export the scene |
| :-- | :-- |
| Maya | **File > Export All**, with `USD Export` or `FBX export` as the file type |
| 3ds Max | **File > Export > Export**, with `USD` or `FBX` as the file type |
| Houdini | **File > Export > Filmbox FBX**, or a USD node in the output network |
| Unreal | Open the Level Sequence, and choose **Export** in the General Options of Sequencer, which saves it as FBX |

| File | What comes along |
| :-- | :-- |
| `.usd` `.usda` `.usdc` `.usdz` | Shapes, animation, skeletons, cameras, lights, materials, textures, smoke and fire |
| `.glb` `.gltf` | Shapes, animation, skeletons, cameras, lights, materials and textures |
| `.fbx` | Shapes, animation, skeletons, cameras, lights, colors and textures |
| `.abc` | Moving shapes, like cloth and water, and moving cameras |
| `.obj` `.ply` `.stl` | A model that stands still, with the colors in the file |

The tool adds what a file still needs: a camera that shows the whole model, and soft studio light.

<h2></h2>

### Check a scene

`check` shows what is in a scene, what the tool adds, and whether it is ready to render:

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
  Camera      Camera (--camera new shows the whole model)
  Files       everything is inside
  Added       soft light from a studio

  Ready to render.
```

It also lists missing textures, and names the [render engine](docs/engine-ids.md) of a Blender scene.

<h2></h2>

### Time a film

`estimate` renders the first, the middle and the last frame to work out the total time:

```console
$ python3 render estimate teapot.blend
Scene     teapot.blend, 24 frames of 640 x 360 with 32 samples
Machine   Apple M5 Max with Blender 5.2.3
Frames    ━━━━━━━━━━━━━━━━━━━━  3 of 3 in 4s
Time      0.87s for each frame, and 1.29s for the first one
Film      about 21s to render 24 frames
```

<h2></h2>

### Choose what to render

`film` and `estimate` take the settings of the scene. These options change them for one render, and `python3 render film --help` shows the rest:

| Option | What it does |
| :-- | :-- |
| `--frames 1-48` | Part of the film, or a few frames: `1,5,10-20`. One frame gives a picture |
| `--resolution 1080` | `720`, `1080`, `1440` or `2160` for widescreen, or a width and height, like `1080x1920` |
| `--samples 256` | More samples give a cleaner picture, and take longer |
| `--camera Side` | Another camera, by its name. In a file from another program, `new` adds one that shows the whole model |
| `--animation Walk` | Another animation in an FBX or glTF file, by its name |
| `--format exr` | `film` saves 16-bit EXR frames for compositing, in place of the PNGs and `film.mp4` |
| `--replace` | `film` deletes the earlier render in the folder first. Leave it out to continue a render that stopped |

<h2></h2>

### Put a scene in one file

`pack` saves a copy of your scene as one `.blend`, with its textures, fonts and sounds inside:

```console
$ python3 render pack teapot.glb --out from-gltf
Packed teapot.glb into from-gltf/teapot.blend
  added: soft light from a studio
```

In a Blender scene, image sequences, movies, volumes and caches stay in their own files, and `pack` lists them.

<h2></h2>

### On a server

The [Dockerfile](Dockerfile) puts Blender 5.2 LTS and this tool in one image, for Linux on x86-64. Its first lines have the commands to build and run the image.

With `--json`, `check`, `estimate`, `film` and `pack` print JSON. `check` ends with exit code 0 when every scene is ready.

`pip install .` adds the tool as the command `qubera-render`.

<h2></h2>

### On Qubera

[Qubera](https://qubera.network) is a decentralized compute network that renders Blender scenes with Cycles. It uses Blender 5.2, and takes one `.blend` file of up to 2 GB with everything inside. `pack` makes that file from a Blender scene saved with 5.2 or older, and from every other format on this page. Run it with Blender 5.2: if you also have a newer one, add `--blender` and the path of 5.2. `check --qubera` says whether the file is ready to send.

<h2></h2>

### License

© 2026 Qubera. This tool has the same license as Blender: the [GNU GPL, version 3 or later](LICENSE). If you share software that contains this code, share its source too, under the same license. Your films stay yours.
