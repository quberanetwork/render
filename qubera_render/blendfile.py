# SPDX-FileCopyrightText: 2026 Qubera
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Read the render engine of each scene straight from a .blend file.

Blender reports only the engines whose add-ons are loaded. When a scene was saved with an
engine that is not loaded, such as OctaneRender, Blender reports its first engine instead.
This reader takes the engine name as it was saved, from the file itself.

It reads both file layouts: the one up to Blender 4.5 (a 12 byte header) and the one from
Blender 5.0 (a 17 byte header with 64 bit block lengths). It reads plain, gzip and zstd
files; zstd needs the `zstandard` module (Blender ships it) or Python 3.14.
"""

import gzip
import struct

__all__ = ["BlendFileError", "read_scenes"]

_ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
_GZIP_MAGIC = b"\x1f\x8b"


class BlendFileError(Exception):
    """The file is not a .blend file this reader understands."""


def _open(path):
    """Return (stream, raw file); close both when done."""
    raw = open(path, "rb")
    magic = raw.read(4)
    raw.seek(0)
    if magic[:2] == _GZIP_MAGIC:
        return gzip.GzipFile(fileobj=raw), raw
    if magic == _ZSTD_MAGIC:
        try:
            import zstandard
        except ImportError:
            zstandard = None
        if zstandard is not None:
            reader = zstandard.ZstdDecompressor().stream_reader(raw, read_across_frames=True)
            return reader, raw
        try:
            from compression import zstd  # Python 3.14 and later
        except ImportError:
            raw.close()
            raise BlendFileError(
                "the file is compressed with zstd; install the zstandard module to read it"
            )
        return zstd.ZstdFile(raw), raw
    return raw, raw


class _Reader:
    def __init__(self, stream):
        self.stream = stream

    def read(self, n):
        data = self.stream.read(n)
        if len(data) != n:
            raise BlendFileError("the file ends in the middle of a block")
        return data

    def skip(self, n):
        try:
            self.stream.seek(n, 1)
            return
        except Exception:
            pass
        while n > 0:
            chunk = self.stream.read(min(n, 1 << 20))
            if not chunk:
                raise BlendFileError("the file ends in the middle of a block")
            n -= len(chunk)


def _header(r):
    if r.read(7) != b"BLENDER":
        raise BlendFileError("not a .blend file")
    first = r.read(1)
    if first in (b"_", b"-"):
        pointer_size = 4 if first == b"_" else 8
        endian = r.read(1)
        version = int(r.read(3))
        layout = "small" if pointer_size == 4 else "legacy"
    elif first.isdigit():
        size = int(first + r.read(1))
        rest = r.read(size - 9)
        if rest[0:1] != b"-":
            raise BlendFileError("unknown .blend header")
        endian = rest[3:4]
        version = int(rest[4:8])
        pointer_size = 8
        layout = "large"
    else:
        raise BlendFileError("unknown .blend header")
    if endian not in (b"v", b"V"):
        raise BlendFileError("unknown byte order in the .blend header")
    return {
        "version": version,
        "pointer_size": pointer_size,
        "order": "<" if endian == b"v" else ">",
        "layout": layout,
    }


def _blocks(r, head):
    order = head["order"]
    if head["layout"] == "large":
        fmt = order + "4siQqq"  # code, sdna index, old pointer, length, count
        size = struct.calcsize(fmt)
        while True:
            code, sdna, _old, length, count = struct.unpack(fmt, r.read(size))
            yield code, length, sdna, count
            if code == b"ENDB":
                return
    else:
        fmt = order + ("4siIii" if head["pointer_size"] == 4 else "4siQii")
        size = struct.calcsize(fmt)
        while True:
            code, length, _old, sdna, count = struct.unpack(fmt, r.read(size))
            yield code, length, sdna, count
            if code == b"ENDB":
                return


def _align4(pos):
    return (pos + 3) & ~3


def _parse_sdna(data, order):
    pos = 0

    def tag(expected):
        nonlocal pos
        if data[pos:pos + 4] != expected:
            raise BlendFileError("unexpected layout of the struct list")
        pos += 4

    def count():
        nonlocal pos
        (n,) = struct.unpack_from(order + "i", data, pos)
        pos += 4
        return n

    def strings(n):
        nonlocal pos
        out = []
        for _ in range(n):
            end = data.index(b"\0", pos)
            out.append(data[pos:end].decode("latin-1"))
            pos = end + 1
        return out

    tag(b"SDNA")
    tag(b"NAME")
    names = strings(count())
    pos = _align4(pos)
    tag(b"TYPE")
    types = strings(count())
    pos = _align4(pos)
    tag(b"TLEN")
    lengths = struct.unpack_from(order + "%dh" % len(types), data, pos)
    pos = _align4(pos + 2 * len(types))
    tag(b"STRC")
    structs = []
    for _ in range(count()):
        type_index, n_fields = struct.unpack_from(order + "hh", data, pos)
        pos += 4
        fields = struct.unpack_from(order + "%dh" % (2 * n_fields), data, pos)
        pos += 4 * n_fields
        structs.append((type_index, list(zip(fields[0::2], fields[1::2]))))
    return names, types, lengths, structs


def _field_size(name, type_length, pointer_size):
    if name.startswith("*") or name.startswith("(*"):
        size = pointer_size
    else:
        size = type_length
    if "[" in name and not name.startswith("(*"):
        for dim in name[name.index("["):].strip("[]").split("]["):
            size *= int(dim)
    return size


def _bare(name):
    name = name.lstrip("*(")
    for stop in ("[", ")"):
        if stop in name:
            name = name[: name.index(stop)]
    return name


class _Layout:
    def __init__(self, sdna, pointer_size):
        self.names, self.types, self.lengths, structs = sdna
        self.pointer_size = pointer_size
        self.by_type = {self.types[t]: (i, fields) for i, (t, fields) in enumerate(structs)}

    def offset(self, struct_name, field):
        index, fields = self.by_type[struct_name]
        pos = 0
        for type_index, name_index in fields:
            name = self.names[name_index]
            if _bare(name) == field:
                return pos, self.types[type_index], name
            pos += _field_size(name, self.lengths[type_index], self.pointer_size)
        raise BlendFileError("field %s.%s not found" % (struct_name, field))

    def index(self, struct_name):
        return self.by_type[struct_name][0]


def _cstring(data):
    return data.split(b"\0", 1)[0].decode("utf-8", "replace")


def read_scenes(path):
    """Return the Blender version that saved the file and, per scene, its name and engine.

    Example: {"version": 502, "scenes": [{"name": "Scene", "engine": "CYCLES"}]}
    """
    stream, raw = _open(path)
    try:
        r = _Reader(stream)
        head = _header(r)
        scene_blocks = []
        sdna = None
        for code, length, sdna_index, count in _blocks(r, head):
            if code == b"SC\0\0":
                scene_blocks.append((sdna_index, r.read(length)))
            elif code == b"DNA1":
                sdna = _parse_sdna(r.read(length), head["order"])
            elif code != b"ENDB":
                r.skip(length)
    finally:
        stream.close()
        raw.close()
    if sdna is None:
        raise BlendFileError("the file has no struct list")

    layout = _Layout(sdna, head["pointer_size"])
    r_offset, r_type, _ = layout.offset("Scene", "r")
    engine_offset, _, engine_name = layout.offset(r_type, "engine")
    engine_size = _field_size(engine_name, 1, head["pointer_size"])
    id_offset, id_type, _ = layout.offset("Scene", "id")
    name_offset, _, name_field = layout.offset(id_type, "name")
    name_size = _field_size(name_field, 1, head["pointer_size"])
    scene_index = layout.index("Scene")

    scenes = []
    for sdna_index, data in scene_blocks:
        if sdna_index != scene_index:
            continue
        start = r_offset + engine_offset
        engine = _cstring(data[start:start + engine_size])
        name = _cstring(data[id_offset + name_offset:id_offset + name_offset + name_size])[2:]
        scenes.append({"name": name, "engine": engine})
    return {"version": head["version"], "layout": head["layout"], "scenes": scenes}


if __name__ == "__main__":
    import json
    import sys

    for p in sys.argv[1:]:
        print(json.dumps({"file": p, **read_scenes(p)}))
