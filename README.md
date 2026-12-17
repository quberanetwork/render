<p align="center">
  <a href="https://qubera.network"><img src=".github/banner.jpg" width="100%" alt="Qubera Network. The terminal shows qubera-render checking two Blender scenes: one is ready to render, the other uses OctaneRender and is missing a file."></a>
</p>

# qubera-render

This tool opens a 3D scene in the app it was made with and tells you what its render needs: the
engine and its settings, the frames, the files, and whether the Qubera worker renders it. It packs a
scene with its files into one folder, and lists the files that cannot go in. It times a few frames
to estimate the whole job, and renders Cycles scenes on your machine or in a container.

It works with Blender (`.blend`) and Cinema 4D (`.c4d`).

## What works today

| | Blender | Cinema 4D |
| --- | --- | --- |
| `check`: engine, settings, files and a verdict | yes | yes |
| `pack`: a scene and its files in one folder | yes | yes |
| `estimate`: time a few frames and work out the whole job | Cycles | not yet |
| `render`: frames and a manifest | Cycles | not yet |

The Qubera worker is the container image in this repository: Blender 5.2 LTS with this tool. It
renders Cycles scenes, so only a Cycles scene can be ready to render. `check` recognizes 25 engines
and says which one a scene uses. Among them are EEVEE, OctaneRender, Arnold and V-Ray, and for
Cinema 4D also Redshift and Corona. [docs/engine-ids.md](docs/engine-ids.md) has the source of every
engine id.

## Install

You need Python 3.9 or later, with Blender for `.blend` files and Cinema 4D for `.c4d` files.

```sh
git clone https://github.com/quberanetwork/render
cd render
python3 -m venv .venv && . .venv/bin/activate
pip install .
```

`python3 -m qubera_render` does the same from the clone, without installing anything.

The tool finds Blender and Cinema 4D in their usual places. To use another one, pass
`--blender PATH` or `--c4dpy PATH`, or set `BLENDER` or `C4DPY`.

## Check a scene

The scenes in the examples below come from a script in this repository. With Blender 5.2 you can
repeat every example. On macOS, `blender` is usually
`/Applications/Blender.app/Contents/MacOS/Blender`.

```sh
blender -b --factory-startup --python examples/blender_scene.py -- shot.blend --frames 48 --samples 128 --resolution 1920x1080
blender -b --factory-startup --python examples/blender_scene.py -- look.blend --engine octane --missing
```

```console
$ qubera-render check shot.blend look.blend
shot.blend
  Scene       shot.blend (Blender 5.2.3 LTS, saved with 5.2)
  Engine      Cycles (Blender)
  Frames      1-48, 48 frames at 24 fps
  Resolution  1920 x 1080
  Samples     128, adaptive (noise threshold 0.01)
  Camera      Camera
  Files       1 used, 0 missing, 0 packed

  Ready to render.

look.blend
  Scene       look.blend (Blender 5.2.3 LTS, saved with 5.2)
  Engine      OctaneRender (OTOY)
  Frames      1-24, 24 frames at 24 fps
  Resolution  640 x 360
  Camera      Camera
  Files       2 used, 1 missing, 0 packed
              missing: textures/missing.png

  Not ready:
  - the Qubera worker does not render OctaneRender scenes yet
  - 1 file missing
```

The exit code is 0 when every scene is ready, 1 when one is not, and 2 when a scene cannot be
read. `--json` prints everything the tool found, one line of JSON per scene.

Blender opens the scene with its add-ons and scripts off, so a `.blend` runs no code during a check.
Cinema 4D is different: it runs the Python in a scene, a Python tag for example, as soon as it opens
the file. Only use this tool on `.c4d` files that you trust.

The engine comes from the file itself: without the add-on of an engine such as OctaneRender,
Blender reports EEVEE instead. A scene that was saved with a newer Blender than the worker's 5.2, or
than yours, is not ready either: an older Blender opens it, but drops what it does not know.

## Pack a scene

```console
$ qubera-render pack look.blend --out packed
Packed 1 file into packed/look.blend
  not packed (image, missing): textures/missing.png
```

For Blender, the files go into the copied `.blend`. Image sequences, movies and caches cannot go in,
so they are listed. For Cinema 4D it is the app's own "Save Project with Assets". The exit code is 1
when a file is left out. The original scene stays as it is.

## Estimate a job

```console
$ qubera-render estimate shot.blend --device cpu --price-per-hour 2
Rendering 3 test frames of Ring on this machine
  frame 1  8.511s
  frame 25  7.703s
  frame 48  10.563s
  Device      CPU
  Settings    1920 x 1080, 128 samples
  Per frame   9.13s, and 8.51s for the first, which also loads the scene
  Whole job   48 frames, 7m 18s
  Cost        0.24 at 2 per hour of this machine
```

The estimate holds for the machine it runs on. Run it where the job will render: on your own
machine, or in the worker image on a server. The first time Blender uses a GPU, it spends up to a
few minutes preparing it. That counts as part of the first frame, so run the estimate a second
time.

## Render

```console
$ qubera-render render shot.blend --frames 1-2 --resolution 320x180 --samples 16 --device cpu --out frames
Rendering 2 frames of Ring into frames
  frame 1  0.079s
  frame 2  0.038s
Done: 2 frames in 0.1s on CPU, listed in frames/manifest.json
```

Each frame is written as soon as it is done. `manifest.json` lists every frame of the run with its
time and its SHA-256. When Blender stops halfway, the manifest says how many frames are there and the
exit code is 2. A scene with missing files is refused, unless you pass `--allow-missing`.

A PNG holds no date, render time or file path, unless the scene burns them into its pictures. On the
CPU, the same scene gives the same file again. On a GPU some pixels can differ a little from one run
to the next, so the SHA-256 differs too.

| Option | |
| --- | --- |
| `--frames` | `1-48` or `1,5,10-20`; the scene's own range when left out |
| `--resolution` | `720`, `1080`, `1440`, `2160` or `1280x720`; the scene's own when left out |
| `--samples` | Cycles samples; the scene's own when left out |
| `--device` | `auto` (a GPU when Cycles finds one), `cpu` or `gpu` |
| `--threads` | CPU threads, all of them when left out |
| `--format` | `png` or `exr` |

## The worker image

The image holds Blender 5.2 LTS, checked against the checksum Blender publishes, and this tool, for
Linux on x86-64. It needs no network. With `--user`, the frames are yours:

```sh
docker build -t qubera-render .
docker run --rm --network none --user "$(id -u):$(id -g)" -v "$PWD:/work" \
  qubera-render check shot.blend
docker run --rm --network none --user "$(id -u):$(id -g)" -v "$PWD:/work" \
  qubera-render render shot.blend --frames 1-2 --out frames
```

On an ARM computer, such as a Mac with Apple silicon, add `--platform linux/amd64` after
`docker build` and `docker run`.

These commands render on the CPU. For an NVIDIA card, install the
[NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html)
and add `--gpus all` after `docker run`. We have not tested the image on an NVIDIA card yet.

## Tests

`python3 -m unittest -v` runs every test that fits your machine: the unit tests, the Blender tests
when it finds Blender, and the Cinema 4D tests when it finds `c4dpy`. The tests build their own
scenes, so the repository holds no scene files. They pass on macOS, with Blender 5.2 and Cinema 4D
2027, and on Linux in the worker image. Windows is not tested yet.

## License

GPL-3.0 or later. The Qubera name and logo are not part of it.
