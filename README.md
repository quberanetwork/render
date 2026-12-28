<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset=".github/images/cover-dark.webp">
  <img alt="Teapot, half of it drawn in thin gold lines and half finished in gold" src=".github/images/cover-light.webp" width="100%">
</picture>
</p>

# Render

Check a Blender scene, see how long its film takes, and render it, from the command line. Try it on the Utah teapot, which everyone in 3D knows, here in gold:

```sh
git clone https://github.com/quberanetwork/render
python3 render example teapot.blend
python3 render film teapot.blend --out teapot
```

You need [Blender](https://www.blender.org/download/) 5.2 or newer and [Python](https://www.python.org/downloads/) 3.9 or newer. On Windows, write `python` for `python3`. When it cannot find your Blender, put the path in the variable `BLENDER`.

<p>
<picture>
  <source media="(prefers-reduced-motion: reduce)" srcset=".github/images/teapot-still.webp">
  <img alt="Gold teapot that turns around once" src=".github/images/teapot.webp" width="100%">
</picture>
</p>

```console
$ python3 render film teapot.blend --out teapot
Scene     teapot.blend, 24 frames of 640 x 360 with 32 samples
Machine   Apple M5 Max
Frames    ━━━━━━━━━━━━━━━━━━━━  24 of 24 in 20s
Film      teapot/film.mp4
```

Every frame is in the folder too. When your computer stops halfway, run the same line again: it keeps the finished frames and renders the others.

## Check a scene

`check` opens a scene the way a render does, and tells you what is still missing:

```console
$ python3 render example draft.blend --engine eevee --missing
Saved draft.blend, a gold teapot that turns around in 24 frames
$ python3 render check draft.blend
draft.blend
  Scene       draft.blend (Blender 5.2.3 LTS, saved with 5.2)
  Engine      EEVEE (Blender)
  Frames      1-24, 24 frames at 24 fps
  Resolution  640 x 360
  Samples     64
  Camera      Camera
  Files       2 used, 1 missing, 0 packed
              missing: textures/missing.png

  Not ready:
  - the scene uses EEVEE, so choose Cycles in Render Properties
  - 1 file missing
```

It reads the engine from the file itself, so it recognizes 25 of them, also when their add-on is not on your computer. `python3 render engines` lists them.

## Time a film

`estimate` renders three frames, from the start, the middle and the end, and works out the rest:

```console
$ python3 render estimate teapot.blend
Scene     teapot.blend, 24 frames of 640 x 360 with 32 samples
Machine   Apple M5 Max
Frames    ━━━━━━━━━━━━━━━━━━━━  3 of 3 in 4s
Time      0.87s for each frame, and 1.29s for the first one
Film      about 21s for 24 frames
```

## Choose what to render

`film` and `estimate` take the settings from your scene, unless you give others:

| | |
| :-- | :-- |
| `--frames 1-48` | Part of the film, or a few frames: `1,5,10-20` |
| `--resolution 1080` | `720`, `1080`, `1440`, `2160`, or a size like `1280x720` |
| `--samples 256` | More samples leave less grain, and take longer |
| `--device cpu` | `cpu` or `gpu`. Without it, a GPU does the work when Cycles can use yours |
| `--format exr` | Frames with 16 bits for each color, to go on with in your own program |

The film on this page has 120 frames of 1280 x 720 with 64 samples.

## Put everything in one file

`pack` makes a copy of your scene with its textures, fonts and linked files inside:

```console
$ python3 render pack teapot.blend --out packed
Packed 1 file into packed/teapot.blend
```

Image sequences, movies and caches stay outside a `.blend` file. When your scene has them, `pack` lists them.

## Cinema 4D

`check` and `pack` read `.c4d` scenes as well, with the Cinema 4D on your computer. Cinema 4D runs the scripts in a scene when it opens, so only give it scenes from people you trust. Blender opens yours with the scripts off.

## On a server

The [Dockerfile](Dockerfile) puts Blender 5.2 LTS and this tool in one image, for Linux on x86-64. It renders without a screen and without internet:

```sh
docker build -t qubera-render render
docker run --rm --network none --user "$(id -u):$(id -g)" -v "$PWD:/work" qubera-render film teapot.blend --out teapot
```

## On Qubera

[Qubera](https://qubera.network) is a decentralized compute network. It renders Blender scenes with Cycles, from one `.blend` file with everything inside, saved in Blender 5.2 or older. `check` tells you whether yours fits, and `pack` makes the file. With the [SDK](https://github.com/quberanetwork/sdk) you order the film from your own program.

## In your own program

With `--json`, every command except `example` prints its answer as JSON. `check` ends with exit code 0 when every scene is ready, 1 when one is not, and 2 when it cannot read a scene. `film` writes `manifest.json`, with the time and the SHA-256 fingerprint of every frame.

`pip install ./render` installs the same tool as the command `qubera-render`.

## Tests

`python3 -m unittest` in this folder makes its own scenes, and renders them with Blender when it finds it. [docs/engine-ids.md](docs/engine-ids.md) tells where the ID of each engine comes from.

## License

[GPL-3.0 or later](LICENSE). The Qubera name and logo are not part of it.
