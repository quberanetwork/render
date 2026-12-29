# SPDX-FileCopyrightText: 2026 Qubera
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The .blend reader, on small files built here in all three layouts."""

import gzip
import os
import struct
import tempfile
import unittest

from qubera_render import blendfile

ENGINE = 32
NAME = 66


def sdna(order, pointer):
    names = ["*next", "name[%d]" % NAME, "id", "r", "frs_sec", "engine[%d]" % ENGINE, "*camera"]
    types = ["char", "short", "int", "ID", "RenderData", "Scene"]
    id_size, rd_size = pointer + NAME, 4 + ENGINE
    lengths = [1, 2, 4, id_size, rd_size, id_size + rd_size + pointer]

    def block(tag, items):
        data = tag + struct.pack(order + "i", len(items))
        data += b"".join(s.encode() + b"\0" for s in items)
        return data + b"\0" * (-len(data) % 4)

    data = b"SDNA" + block(b"NAME", names) + block(b"TYPE", types)
    data += b"TLEN" + struct.pack(order + "%dh" % len(lengths), *lengths)
    data += b"\0" * (-len(data) % 4)
    structs = [
        (3, [(0, 0), (0, 1)]),  # ID: *next (pointer), name[66]
        (4, [(2, 4), (0, 5)]),  # RenderData: int frs_sec, char engine[32]
        (5, [(3, 2), (4, 3), (0, 6)]),  # Scene: ID id, RenderData r, *camera
    ]
    data += b"STRC" + struct.pack(order + "i", len(structs))
    for type_index, fields in structs:
        data += struct.pack(order + "hh", type_index, len(fields))
        for f in fields:
            data += struct.pack(order + "hh", *f)
    return data


def scene_bytes(order, pointer, name, engine):
    data = b"\0" * pointer + ("SC" + name).encode().ljust(NAME, b"\0")
    data += struct.pack(order + "i", 25) + engine.encode().ljust(ENGINE, b"\0")
    return data + b"\0" * pointer


def build(layout, scenes, order="<"):
    pointer = 4 if layout == "small" else 8
    if layout == "large":
        out = b"BLENDER17-01v0502"

        def head(code, length, index):
            return struct.pack(order + "4siQqq", code, index, 0x1000, length, 1)
    else:
        out = b"BLENDER" + (b"_" if pointer == 4 else b"-") + b"v405"
        fmt = order + ("4siIii" if pointer == 4 else "4siQii")

        def head(code, length, index):
            return struct.pack(fmt, code, length, 0x1000, index, 1)

    out += head(b"REND", 8, 0) + b"\0" * 8
    for name, engine in scenes:
        data = scene_bytes(order, pointer, name, engine)
        out += head(b"SC\0\0", len(data), 2) + data
    data = sdna(order, pointer)
    out += head(b"DNA1", len(data), 0) + data
    out += head(b"ENDB", 0, 0)
    return out


class BlendFileTest(unittest.TestCase):
    def read(self, data, gz=False):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "scene.blend")
            with open(path, "wb") as f:
                f.write(gzip.compress(data) if gz else data)
            return blendfile.read_scenes(path)

    def test_every_layout(self):
        scenes = [("Main", "CYCLES"), ("Look", "octane")]
        for layout in ("small", "legacy", "large"):
            with self.subTest(layout=layout):
                info = self.read(build(layout, scenes))
                self.assertEqual(info["layout"], layout)
                self.assertEqual(
                    info["scenes"],
                    [{"name": "Main", "engine": "CYCLES"}, {"name": "Look", "engine": "octane"}],
                )

    def test_gzip(self):
        info = self.read(build("legacy", [("Scene", "BLENDER_EEVEE_NEXT")]), gz=True)
        self.assertEqual(info["scenes"][0]["engine"], "BLENDER_EEVEE_NEXT")

    def test_not_a_blend_file(self):
        with self.assertRaises(blendfile.BlendFileError):
            self.read(b"PNG not a blend file at all")


if __name__ == "__main__":
    unittest.main()
