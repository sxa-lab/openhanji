"""Small reproducible adversarial corpus; not exhaustive fuzz coverage."""

import io
import random
import struct
import zipfile

import pytest

import openhanji
from openhanji import (
    CorruptedFileError,
    NotSupportedError,
    ParseOptions,
    ResourceLimits,
)
from openhanji.parsers.hwp_records import Limits, records


def _record(payload, *, level=0, extended=False):
    header = 67 | level << 10 | (0xFFF if extended else len(payload)) << 20
    return (
        struct.pack("<I", header)
        + (struct.pack("<I", len(payload)) if extended else b"")
        + payload
    )


@pytest.mark.parametrize("seed", [0, 17, 104729])
def test_seeded_record_truncation_and_extended_lengths(seed):
    rng = random.Random(seed)
    for _ in range(80):
        payload = rng.randbytes(rng.randrange(1, 257))
        extended = bool(rng.getrandbits(1))
        encoded = _record(payload, extended=extended)
        assert list(records(encoded, "seeded"))[0].payload == payload
        cut = rng.randrange(1, len(encoded))
        with pytest.raises(CorruptedFileError, match="truncated"):
            list(records(encoded[:cut], "seeded"))
        # An untrusted extended length must fail before allocating its payload.
        huge = struct.pack("<II", 67 | 0xFFF << 20, rng.randrange(2**31, 2**32))
        with pytest.raises(CorruptedFileError, match="truncated payload"):
            list(records(huge + payload, "seeded"))


@pytest.mark.parametrize("seed", [1, 23, 65537])
def test_seeded_record_count_and_nesting_caps(seed):
    rng = random.Random(seed)
    for _ in range(40):
        cap = rng.randrange(1, 32)
        chain = b"".join(_record(b"", level=i) for i in range(cap + 2))
        with pytest.raises(NotSupportedError, match="record/depth limit"):
            list(records(chain, "nested", Limits(depth=cap)))
        with pytest.raises(NotSupportedError, match="record/depth limit"):
            list(records(_record(b"") * (cap + 1), "count", Limits(records=cap)))


def _archive(parts):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        for name, content in parts:
            archive.writestr(name, content)
    return data.getvalue()


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
def test_dtd_is_rejected_before_entity_expansion(encoding):
    xml = (
        f'<?xml version="1.0" encoding="{encoding}"?>'
        '<!DOCTYPE sec [<!ENTITY a "payload"><!ENTITY b "&a;&a;">]>'
        "<sec><p><run><t>&b;</t></run></p></sec>"
    ).encode(encoding)
    with pytest.raises(NotSupportedError, match="DTD"):
        openhanji.open(_archive([("Contents/section0.xml", xml)]))


def test_xml_depth_and_element_limits():
    for xml, limits, message in [
        (
            "<sec>" + "<p>" * 12 + "</p>" * 12 + "</sec>",
            ResourceLimits(depth=8),
            "depth limit",
        ),
        (
            "<sec>" + "<p/>" * 20 + "</sec>",
            ResourceLimits(xml_elements=10),
            "element limit",
        ),
    ]:
        with pytest.raises(NotSupportedError, match=message):
            openhanji.open(
                _archive([("Contents/section0.xml", xml)]),
                options=ParseOptions(limits=limits),
            )


def test_duplicate_zip_parts_rejected():
    with pytest.warns(UserWarning, match="Duplicate name"):
        data = _archive([("Contents/section0.xml", "<sec/>")] * 2)
    with pytest.raises(CorruptedFileError, match="duplicate part"):
        openhanji.open(data)


@pytest.mark.parametrize(
    "manifest, message",
    [
        ("", "Unresolved spine reference"),
        ('<item id="missing" href="missing.xml"/>', "Missing spine part"),
    ],
)
def test_missing_manifest_spine_references(manifest, message):
    package = (
        f"<package><manifest>{manifest}</manifest>"
        '<spine><itemref idref="missing"/></spine></package>'
    )
    with pytest.raises(CorruptedFileError, match=message):
        openhanji.open(
            _archive(
                [
                    ("Contents/content.hpf", package),
                    ("Contents/section0.xml", "<sec/>"),
                ]
            )
        )


def test_oversized_hwp_header_rejected_before_stream_materialization(
    tmp_path, monkeypatch
):
    import olefile

    from tests.helpers.hwp_fixtures import write_ole

    path = write_ole(
        tmp_path / "oversized.hwp",
        {
            "FileHeader": b"HWP Document File".ljust(32, b"\0") + bytes(65536),
        },
    )
    reads = []
    original = olefile.OleFileIO.openstream

    def track(ole, name):
        reads.append(name)
        return original(ole, name)

    monkeypatch.setattr(olefile.OleFileIO, "openstream", track)
    with pytest.raises(CorruptedFileError, match="FileHeader"):
        openhanji.open(
            path, options=ParseOptions(limits=ResourceLimits(part_bytes=256))
        )
    assert reads == []


def test_hwpx_text_budget_is_enforced():
    data = _archive(
        [
            (
                "Contents/section0.xml",
                "<sec><p><run><t>" + "x" * 100 + "</t></run></p></sec>",
            )
        ]
    )
    with pytest.raises(NotSupportedError, match="text.*limit"):
        openhanji.open(data, options=ParseOptions(limits=ResourceLimits(text_units=1)))


def test_hwp_part_count_limit_precedes_parser_stream_reads(tmp_path, monkeypatch):
    import olefile

    from openhanji.parsers.hwp import HwpParser
    from tests.helpers.hwp_fixtures import make_hwp

    path = make_hwp(tmp_path / "parts.hwp")
    parser = HwpParser()
    parser.max_parts = 1
    reads = []
    original = olefile.OleFileIO.openstream

    def track(ole, name):
        reads.append(name)
        return original(ole, name)

    monkeypatch.setattr(olefile.OleFileIO, "openstream", track)
    with pytest.raises(NotSupportedError, match="part count limit"):
        parser.parse(path)
    assert reads == []
    # Exercise public options wiring as well as the direct parser preflight.
    with pytest.raises(NotSupportedError, match="part count limit"):
        openhanji.open(path, options=ParseOptions(limits=ResourceLimits(parts=1)))


def test_chart_expansion_obeys_configured_xml_element_budget():
    data = _archive(
        [
            (
                "Contents/section0.xml",
                '<sec><p><run><chart chartIDRef="Chart/chart.xml"/></run></p></sec>',
            ),
            (
                "Chart/chart.xml",
                '<chart><ser><cat><pt idx="0"><v>A</v></pt></cat>'
                '<val><pt idx="0"><v>1</v></pt></val></ser></chart>',
            ),
        ]
    )
    # Both XML inputs fit; the generated cached-data table exceeds twelve nodes.
    with pytest.raises(NotSupportedError, match="Chart expansion element limit"):
        openhanji.open(
            data, options=ParseOptions(limits=ResourceLimits(xml_elements=12))
        )
    assert len(openhanji.open(data).tables) == 1
