"""Synthetic CFB/HWP fixtures. No private documents or converter required."""

import math
import struct
import zlib
from pathlib import Path

FREE = 0xFFFFFFFF
END = 0xFFFFFFFE
FAT = 0xFFFFFFFD


def record(tag, payload=b"", level=0):
    size = len(payload)
    return (
        struct.pack("<I", tag | level << 10 | min(size, 0xFFF) << 20)
        + (struct.pack("<I", size) if size >= 0xFFF else b"")
        + payload
    )


def control(name):
    return name.encode("ascii")[::-1]


def anchor(name, code=11):
    return struct.pack("<H", code) + control(name) + bytes(8) + struct.pack("<H", code)


def paragraph(text, level=0, shape=0, style=0, runs=None):
    data = text.encode("utf-16le") if isinstance(text, str) else text
    header = struct.pack(
        "<IIHBBHHIH", len(data) // 2, 0, shape, style, 0, len(runs or []), 0, 0, 0
    ) + bytes(2)
    result = record(66, header, level) + record(67, data, level + 1)
    if runs:
        result += record(68, b"".join(struct.pack("<II", *r) for r in runs), level + 1)
    return result


def raw_deflate(data):
    c = zlib.compressobj(wbits=-15)
    return c.compress(data) + c.flush()


def write_ole(path: Path, streams: dict[str, bytes]):
    # v3 CFB with mini streams and regular FAT chains. Small test-only writer.
    entries = [{"name": "Root Entry", "kind": 5, "children": [], "data": b""}]
    by_path = {"": 0}
    for name, data in streams.items():
        parts = name.split("/")
        parent = ""
        for part in parts[:-1]:
            full = (parent + "/" + part).strip("/")
            if full not in by_path:
                idx = len(entries)
                by_path[full] = idx
                entries[by_path[parent]]["children"].append(idx)
                entries.append({"name": part, "kind": 1, "children": [], "data": b""})
            parent = full
        idx = len(entries)
        entries[by_path[parent]]["children"].append(idx)
        entries.append({"name": parts[-1], "kind": 2, "children": [], "data": data})
    sectors = []
    chains = []

    def allocate(data):
        if not data:
            return END
        start = len(sectors)
        pieces = [data[i : i + 512].ljust(512, b"\0") for i in range(0, len(data), 512)]
        sectors.extend(pieces)
        chains.append((start, len(pieces)))
        return start

    mini = bytearray()
    minifat = []
    for e in entries[1:]:
        data = e["data"]
        e["size"] = len(data)
        e["start"] = END
        if e["kind"] == 2 and data:
            if len(data) < 4096:
                start = len(minifat)
                n = math.ceil(len(data) / 64)
                e["start"] = start
                mini.extend(data.ljust(n * 64, b"\0"))
                minifat.extend([start + i + 1 if i < n - 1 else END for i in range(n)])
            else:
                e["start"] = allocate(data)
    entries[0]["size"] = len(mini)
    entries[0]["start"] = allocate(bytes(mini))
    mini_start = allocate(b"".join(struct.pack("<I", v) for v in minifat))
    mini_count = math.ceil(len(minifat) * 4 / 512)
    directory = bytearray()
    for i, e in enumerate(entries):
        d = bytearray(128)
        name = (e["name"] + "\0").encode("utf-16le")
        d[: len(name)] = name
        struct.pack_into("<HBB", d, 64, len(name), e["kind"], 1)
        right = FREE
        for parent in entries:
            if i in parent["children"]:
                siblings = parent["children"]
                pos = siblings.index(i)
                if pos + 1 < len(siblings):
                    right = siblings[pos + 1]
        child = e["children"][0] if e["children"] else FREE
        struct.pack_into("<III", d, 68, FREE, right, child)
        struct.pack_into("<IQ", d, 116, e.get("start", END), e.get("size", 0))
        directory.extend(d)
    dir_start = allocate(bytes(directory))
    fat_count = 1
    while math.ceil((len(sectors) + fat_count) / 128) > fat_count:
        fat_count += 1
    if fat_count > 109:
        raise ValueError("fixture too large")
    fat_start = len(sectors)
    fat = [FREE] * (fat_count * 128)
    for start, n in chains:
        for j in range(n):
            fat[start + j] = start + j + 1 if j < n - 1 else END
    for j in range(fat_count):
        fat[fat_start + j] = FAT
    raw = b"".join(struct.pack("<I", v) for v in fat)
    sectors.extend(raw[j : j + 512] for j in range(0, len(raw), 512))
    header = bytearray(512)
    header[:8] = bytes.fromhex("d0cf11e0a1b11ae1")
    struct.pack_into("<HHHHH", header, 24, 0x3E, 3, 0xFFFE, 9, 6)
    struct.pack_into(
        "<IIIIIIIII",
        header,
        40,
        0,
        fat_count,
        dir_start,
        0,
        4096,
        mini_start,
        mini_count,
        END,
        0,
    )
    struct.pack_into(
        "<109I",
        header,
        76,
        *([fat_start + i for i in range(fat_count)] + [FREE] * (109 - fat_count)),
    )
    path.write_bytes(header + b"".join(sectors))
    return path


def make_hwp(
    path,
    body=None,
    compressed=True,
    flags=0,
    version=0x05000302,
    docinfo=b"",
    assets=None,
    encryption_version=0,
):
    header = (
        b"HWP Document File".ljust(32, b"\0")
        + struct.pack("<II", version, flags | int(compressed))
        + bytes(216)
    )
    header = header[:44] + struct.pack("<I", encryption_version) + header[48:]
    streams = {
        "FileHeader": header,
        "DocInfo": raw_deflate(docinfo) if compressed else docinfo,
    }
    for number, data in (body or {0: paragraph("한글 Hello\r")}).items():
        streams[f"BodyText/Section{number}"] = raw_deflate(data) if compressed else data
    streams.update(assets or {})
    return write_ole(path, streams)


def table(cells, rows, cols, level=1):
    common = control("tbl ") + struct.pack("<IIIII", 0, 0, 0, 7200, 3600) + bytes(22)
    definition = (
        struct.pack("<IHHH", 0, rows, cols, 0) + bytes(8) + bytes(rows * 2) + bytes(4)
    )
    data = record(71, common, level) + record(77, definition, level + 1)
    for col, row, cspan, rspan, content in cells:
        payload = struct.pack(
            "<IIHHHHII", 1, 0, col, row, cspan, rspan, 7200, 3600
        ) + bytes(10)
        data += record(72, payload, level + 1) + content
    return data


def picture(asset_id=1, level=1):
    common = control("gso ") + struct.pack("<IIIII", 0, 0, 0, 7200, 3600) + bytes(22)
    payload = bytearray(78)
    struct.pack_into("<H", payload, 71, asset_id)
    return (
        record(71, common, level)
        + record(
            76,
            control("$pic") * 2 + bytes(42) + struct.pack("<H", 1) + bytes(144),
            level + 1,
        )
        + record(85, bytes(payload), level + 2)
    )


def bindata(storage_id=1, extension="png", compression=0):
    return record(
        18,
        struct.pack("<HHH", 1 | compression, storage_id, len(extension))
        + extension.encode("utf-16le"),
    )


def string(value):
    return struct.pack("<H", len(value.encode("utf-16le")) // 2) + value.encode(
        "utf-16le"
    )


def numbering(version=0x05000302):
    heads = b"".join(
        struct.pack("<IhhI", 0, 0, 0, 0xFFFFFFFF) + string(f"^{level + 1}.")
        for level in range(7)
    )
    result = heads + struct.pack("<H", 1)
    if version >= 0x05000205:
        result += struct.pack("<7I", *range(1, 8))
    if version >= 0x05010000:
        result += b"".join(
            struct.pack("<IhhI", 0, 0, 0, 0xFFFFFFFF) + string(f"^{level + 8}.")
            for level in range(3)
        )
        result += struct.pack("<3I", 8, 9, 10)
    return result


def formatting_docinfo():
    # One Hangul font, one Latin font; two character shapes and three paragraph shapes.
    mapping = [0, 1, 1, 0, 0, 0, 0, 0, 0, 2, 0, 0, 1, 3, 2, 0, 0, 0]
    data = record(17, struct.pack("<18I", *mapping))
    data += record(19, b"\0" + string("돋움")) + record(19, b"\0" + string("Arial"))
    for flags, size, color in [(0, 1000, 0), (3 | 4, 1400, 0x332211)]:
        payload = bytes(14) + bytes([100] * 7) + bytes(7) + bytes([100] * 7) + bytes(7)
        payload += struct.pack("<iIbbIIII", size, flags, 0, 0, color, 0, 0, 0)
        data += record(21, payload + bytes(6))
    data += record(24, bytes(12) + "•".encode("utf-16le"))
    for flags in [4, (1 << 23) | (1 << 25) | 12, (3 << 23) | (2 << 25) | 4]:
        payload = bytearray(struct.pack("<I", flags) + bytes(50))
        if (flags >> 23) & 3 == 3:
            struct.pack_into("<H", payload, 30, 1)
        data += record(25, bytes(payload))
    data += record(
        26, string("본문") + string("Normal") + struct.pack("<BBhHH", 0, 0, 1042, 0, 0)
    )
    data += record(
        26,
        string("제목 2")
        + string("Heading 2")
        + struct.pack("<BBhHH", 0, 0, 1042, 1, 1),
    )
    return data


def summary_properties(values):
    offset = 8 + len(values) * 8
    table = bytearray()
    data = bytearray()
    for key, typ, value in values:
        payload = struct.pack("<I", typ) + value
        payload = payload.ljust((len(payload) + 3) // 4 * 4, b"\0")
        table.extend(struct.pack("<II", key, offset + len(data)))
        data.extend(payload)
    section = struct.pack("<II", offset + len(data), len(values)) + table + data
    return (
        struct.pack("<HHI", 0xFFFE, 0, 0)
        + bytes(16)
        + struct.pack("<I", 1)
        + bytes(16)
        + struct.pack("<I", 48)
        + section
    )


def shape_component(kind, content=b"", level=2, root=False, size=(7200, 3600)):
    prefix = control(kind) * (2 if root else 1)
    scalars = struct.pack(
        "<iiHHIIII", 0, 0, 0, 0, size[0], size[1], size[0], size[1]
    ) + bytes(14)
    matrices = struct.pack("<H", 1) + bytes(48 + 96)
    return record(76, prefix + scalars + matrices, level) + content


def drawing(content, level=1):
    common = control("gso ") + struct.pack("<IIIII", 0, 0, 0, 14400, 7200) + bytes(22)
    return record(71, common, level) + content


def picture_component(asset_id=1, level=3, size=(3600, 1800)):
    data = bytearray(78)
    struct.pack_into("<H", data, 71, asset_id)
    return shape_component("$pic", record(85, bytes(data), level + 1), level, size=size)


def textbox_component(content, level=3, root=False):
    return shape_component(
        "$rec",
        record(72, bytes(33), level + 1) + content + record(79, bytes(33), level + 1),
        level,
        root=root,
    )
