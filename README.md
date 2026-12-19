<p align="center">
  <a href="https://qubera.network"><img src=".github/banner.jpg" width="100%" alt="Qubera Network. The terminal shows qubera-render checking two Blender scenes: one is ready to render, the other uses OctaneRender and is missing a file."></a>
</p>

# qubera-render

qubera-render checks and packs Blender (`.blend`) and Cinema 4D (`.c4d`) scenes, and estimates and
renders Cycles scenes, from the command line. It opens each scene in the app it was made with and
reports the engine, settings, frames and files, and whether the Qubera worker can render it.

## What it does

| | Blender | Cinema 4D |
| --- | --- | --- |
| `check`: engine, settings, files and a verdict | yes | yes |
| `pack`: a scene and its files in one folder | yes | yes |
| `estimate`: time a few frames and work out the whole job | Cycles | no |
| `render`: frames and a manifest | Cycles | no |

The Qubera worker is the container image in this repository: Blender 5.2 LTS with this tool. It
renders Cycles scenes only. `check` recognizes 25 engines, including EEVEE, OctaneRender, Arnold and
V-Ray, and for Cinema 4D also Redshift and Corona. [docs/engine-ids.md](docs/engine-ids.md) lists
the source of each engine id.

## Install

You need Python 3.9 or later, with Blender for `.blend` files and Cinema 4D for `.c4d` files.

```sh
git clone https://github.com/quberanetwork/render
cd render
python3 -m venv .venv && . .venv/bin/activate
pip install .
```

To run the tool from the clone without installing it, use `python3 -m qubera_render`.

The tool finds Blender and Cinema 4D in their usual places. To use another one, pass
`--blender PATH` or `--c4dpy PATH`, or set `BLENDER` or `C4DPY`.

## Check a scene

A script in this repository builds the example scenes with Blender 5.2. On macOS, `blender` is
usually `/Applications/Blender.app/Contents/MacOS/Blender`.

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

`check` exits with code 0 when every scene is ready, 1 when one is not, and 2 when it cannot read a
scene. `--json` prints everything it found, one line of JSON per scene.

Blender opens the scene with its add-ons and scripts off, so a `.blend` runs no code during a check.
Cinema 4D runs the Python in a scene, a Python tag for example, as soon as it opens the file. Use
this tool only on `.c4d` files that you trust.

`check` reads the engine from the file itself: without the OctaneRender add-on, Blender would report
EEVEE instead. A scene saved with a newer Blender than yours or the worker's 5.2 is not ready: an
older Blender opens it, but drops what it does not know.

## Pack a scene

```console
$ qubera-render pack look.blend --out packed
Packed 1 file into packed/look.blend
  not packed (image, missing): textures/missing.png
```

For Blender, `pack` puts the files into a copy of the `.blend`. It lists image sequences, movies and
caches, which cannot go in. For Cinema 4D it uses the app's own "Save Project with Assets". `pack`
exits with code 1 when it leaves a file out. It never changes the original scene.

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

Run `estimate` where the job will render: on your own machine, or in the worker image on a server.
The first time Blender uses a GPU, it spends up to a few minutes preparing it. That time counts
towards the first frame, so run the estimate a second time.

## Render

```console
$ qubera-render render shot.blend --frames 1-2 --resolution 320x180 --samples 16 --device cpu --out frames
Rendering 2 frames of Ring into frames
  frame 1  0.079s
  frame 2  0.038s
Done: 2 frames in 0.1s on CPU, listed in frames/manifest.json
```

`render` writes each frame as soon as it is done. `manifest.json` lists every frame of the run with
its time and its SHA-256. When Blender stops halfway, the manifest says how many frames are there
and `render` exits with code 2. It refuses a scene with missing files unless you pass
`--allow-missing`.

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

The image is for Linux on x86-64. It holds this tool and Blender 5.2 LTS, checked against the
checksum Blender publishes, and it needs no network. With `--user`, the frames are yours:

```sh
docker build -t qubera-render .
docker run --rm --network none --user "$(id -u):$(id -g)" -v "$PWD:/work" \
  qubera-render check shot.blend
docker run --rm --network none --user "$(id -u):$(id -g)" -v "$PWD:/work" \
  qubera-render render shot.blend --frames 1-2 --out frames
```

On an ARM computer, such as a Mac with Apple silicon, add `--platform linux/amd64` after
`docker build` and `docker run`. These commands render on the CPU.

## Tests

`python3 -m unittest -v` runs the unit tests, the Blender tests when it finds Blender, and the
Cinema 4D tests when it finds `c4dpy`. The tests build their own scenes. They pass on macOS, with
Blender 5.2 and Cinema 4D 2027, and on Linux in the worker image.

## License

GPL-3.0 or later. The Qubera name and logo are not part of it.
