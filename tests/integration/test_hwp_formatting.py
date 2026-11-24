import pytest
from openhanji.document import ParagraphStyle

import openhanji
from tests.helpers.hwp_fixtures import anchor, formatting_docinfo, make_hwp, paragraph


def test_formatting_spans_use_source_utf16_positions(tmp_path):
    text = "한😀".encode("utf-16le") + anchor("cold", 2) + "AB\r".encode("utf-16le")
    from tests.helpers.hwp_fixtures import control, record

    body = paragraph(text, runs=[(0, 0), (11, 1)]) + record(
        71, control("cold") + bytes(12), 1
    )
    doc = openhanji.open(
        make_hwp(tmp_path / "a.hwp", docinfo=formatting_docinfo(), body={0: body}),
        strict=True,
    )
    p = doc.paragraphs[0]
    assert p.text == "한😀AB" and "".join(r.text for r in p.runs) == p.text
    assert [r.text for r in p.runs] == ["한😀", "AB"]
    last = p.runs[-1]
    assert last.bold and last.italic and last.underline
    assert (
        last.font_size == 14 and last.color == "#112233" and last.font_face == "Arial"
    )
    assert p.align == "left" and p.style_name == "본문"


@pytest.mark.parametrize(
    "mode,expected",
    [
        ("auto", ParagraphStyle.HEADING2),
        ("structural", ParagraphStyle.HEADING2),
        ("none", ParagraphStyle.BODY),
    ],
)
def test_heading_modes_and_lists(tmp_path, mode, expected):
    body = paragraph("제목\r", shape=1, style=1, runs=[(0, 1)]) + paragraph(
        "항목\r", shape=2, runs=[(0, 0)]
    )
    doc = openhanji.open(
        make_hwp(tmp_path / "a.hwp", docinfo=formatting_docinfo(), body={0: body}),
        heading_detection=mode,
    )
    assert doc.paragraphs[0].style == expected
    assert doc.paragraphs[1].style == ParagraphStyle.LIST_UNORDERED
    assert doc.paragraphs[1].level == 2


def test_version_required_formatting_tail_is_not_silently_ignored(tmp_path):
    from tests.helpers.hwp_fixtures import record

    data = record(21, bytes(68))  # v5.0.3.2 also requires border/strike-color fields
    with pytest.raises(openhanji.CorruptedFileError):
        openhanji.open(make_hwp(tmp_path / "bad.hwp", docinfo=data))


def test_docinfo_declared_counts_are_validated(tmp_path):
    import struct

    from tests.helpers.hwp_fixtures import record

    data = record(17, struct.pack("<15I", 0, 1, *([0] * 13)))
    with pytest.raises(openhanji.CorruptedFileError):
        openhanji.open(make_hwp(tmp_path / "bad.hwp", docinfo=data))


def test_ordered_list_uses_definition_and_reports_missing_reference(tmp_path, caplog):
    import struct

    from openhanji.document import ParagraphStyle

    from tests.helpers.hwp_fixtures import record
    from tests.unit.test_hwp_docinfo import numbering

    shape = bytearray(54)
    struct.pack_into("<I", shape, 0, (2 << 23) | (1 << 25))
    struct.pack_into("<H", shape, 30, 1)
    data = record(23, numbering()) + record(25, bytes(shape))
    p = make_hwp(tmp_path / "ordered.hwp", docinfo=data, body={0: paragraph("item\r")})
    doc = openhanji.open(p, strict=True)
    assert doc.paragraphs[0].style == ParagraphStyle.LIST_ORDERED
    assert doc.paragraphs[0].level == 1
    assert "  1. item" in doc.to_markdown()
    struct.pack_into("<H", shape, 30, 2)
    p = make_hwp(
        tmp_path / "missing.hwp",
        docinfo=record(23, numbering()) + record(25, bytes(shape)),
    )
    openhanji.open(p)
    assert "missing numbering reference 2" in caplog.text
    with pytest.raises(openhanji.UnknownRecordError):
        openhanji.open(p, strict=True)


def test_empty_paragraph_retains_alignment_and_style(tmp_path):
    doc = openhanji.open(
        make_hwp(
            tmp_path / "empty.hwp",
            body={0: paragraph("\r")},
            docinfo=formatting_docinfo(),
        ),
        strict=True,
    )
    assert doc.paragraphs[0].text == ""
    assert doc.paragraphs[0].align == "left"
    assert doc.paragraphs[0].style_name == "본문"


def test_docinfo_formatting_definitions_and_references_are_retained(tmp_path):
    import json

    doc = openhanji.open(
        make_hwp(
            tmp_path / "definitions.hwp",
            docinfo=formatting_docinfo(),
            body={0: paragraph("stored\r", runs=[(0, 1)])},
        )
    )
    p = doc.paragraphs[0]
    assert p.runs[0].formatting == {"source": "DocInfo", "character_shape_id": "1"}
    assert p.formatting["paragraph_shape_id"] == "0"
    definitions = [
        a
        for a in doc.sections[0].annotations
        if a.get("type") == "formatting_definition"
    ]
    character = next(
        a for a in definitions if a["record_tag"] == 21 and a["definition_id"] == "1"
    )
    assert character["payload_hex"]
    assert character["source"] == "DocInfo" and character["source_ref"]
    rich = json.loads(doc.to_json(schema_version=2))
    assert rich["nodes"][0]["runs"][0]["formatting"] == p.runs[0].formatting
