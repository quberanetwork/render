# SPDX-FileCopyrightText: 2026 Qubera
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Inside Blender: join the frames of a render to one film, an MP4 file with H.264 video.

Options (JSON): folder, files (the frames, in order), resolution ([w, h]), fps, fps_base, film.
"""

import os
import sys

import bpy

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _blender  # noqa: E402


def main():
    out, o = _blender.args()
    scene = bpy.context.scene
    render = scene.render
    # H.264 takes even sides only: one row or column falls off when a side is odd.
    render.resolution_x, render.resolution_y = (side // 2 * 2 for side in o["resolution"])
    render.resolution_percentage = 100
    render.fps, render.fps_base = o["fps"], o["fps_base"]
    scene.view_settings.view_transform = "Standard"  # the frames already have their final colors

    editor = scene.sequence_editor_create()
    strips = editor.strips if hasattr(editor, "strips") else editor.sequences
    first, *others = o["files"]
    strip = strips.new_image("frames", os.path.join(o["folder"], first), 1, 1,
                             fit_method="ORIGINAL")
    for name in others:
        strip.elements.append(name)
    scene.frame_start, scene.frame_end = 1, len(o["files"])

    image, video = render.image_settings, render.ffmpeg
    if hasattr(image, "media_type"):
        image.media_type = "VIDEO"
    image.file_format = "FFMPEG"
    video.format, video.codec, video.audio_codec = "MPEG4", "H264", "NONE"
    video.constant_rate_factor, video.ffmpeg_preset = "PERC_LOSSLESS", "GOOD"
    render.use_file_extension = False
    render.filepath = o["film"]
    try:
        bpy.ops.render.render(animation=True)
    except RuntimeError as error:
        _blender.write(out, {"error": str(error).strip()})
        return
    _blender.write(out, {"bytes": os.path.getsize(o["film"])})


main()
