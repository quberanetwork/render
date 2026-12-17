# Changelog

## 0.1.0 (unreleased)

- `check` reads Blender and Cinema 4D scenes: engine, frames, resolution, samples, camera, files
  and a verdict.
- It recognizes 25 render engines from the id in the file, also when an engine's add-on is not
  installed.
- `pack` puts a scene and the files it uses, linked libraries too, into one folder.
- `estimate` times a few Cycles frames and works out the whole job, with an optional price per
  hour.
- `render` writes Cycles frames and a manifest with the time and SHA-256 of each one. A PNG holds no
  date, render time or file path.
- The worker image: Blender 5.2 LTS with this tool.
