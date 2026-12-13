import json
import struct

import pytest

import openhanji
from tests.helpers.hwp_fixtures import (
    anchor,
    bindata,
    control,
    make_hwp,
    paragraph,
    picture,
    record,
    string,
)


def test_headers_footers_notes_and_equation(tmp_path):
    text = (
        "body".encode("utf-16le")
        + anchor("head", 16)
        + anchor("foot", 16)
        + anchor("fn  ", 17)
        + anchor("eqed")
        + "\r".encode("utf-16le")
    )
    body = paragraph(text)
    for name, value in [("head", "header"), ("foot", "footer"), ("fn  ", "note")]:
        body += (
            record(71, control(name) + bytes(14), 1)
            + record(72, bytes(8), 2)
            + paragraph(value + "\r", 2)
        )
    body += record(71, control("eqed") + bytes(42), 1) + record(88, bytes(14), 2)
    doc = openhanji.open(make_hwp(tmp_path / "a.hwp", body={0: body}), strict=True)
    assert len(doc.headers) == 1 and doc.headers[0].text == "header"
    assert len(doc.footers) == 1 and doc.footers[0].text == "footer"
    assert doc.paragraphs[0].text == "body[수식]"
    note = next(r for r in doc.paragraphs[0].runs if r.children)
    assert note.text == "" and note.children[0].text == "note"
    assert (
        doc.to_text()
        == "[header: header]\nbody[footnote: note][수식]\n[footer: footer]"
    )


def test_hyperlink_span_only(tmp_path):
    text = (
        "before ".encode("utf-16le")
        + anchor("%hlk", 3)
        + "link".encode("utf-16le")
        + anchor("%hlk", 4)
        + " after\r".encode("utf-16le")
    )
    field = (
        control("%hlk") + bytes(5) + string("https://example.com/a;1;0;0;") + bytes(4)
    )
    doc = openhanji.open(
        make_hwp(tmp_path / "a.hwp", body={0: paragraph(text) + record(71, field, 1)}),
        strict=True,
    )
    assert [(r.text, r.href) for r in doc.paragraphs[0].runs if r.text] == [
        ("before ", None),
        ("link", "https://example.com/a"),
        (" after", None),
    ]
    assert "[link](https://example.com/a)" in doc.to_markdown()


def test_nested_image_in_header_has_unique_sequence(tmp_path):
    text = anchor("head", 16) + anchor("gso ") + "\r".encode("utf-16le")
    body = (
        paragraph(text)
        + record(71, control("head") + bytes(14), 1)
        + record(72, bytes(8), 2)
        + paragraph(anchor("gso ") + "\r".encode("utf-16le"), 2)
        + picture(level=3)
        + picture()
    )
    doc = openhanji.open(
        make_hwp(
            tmp_path / "a.hwp",
            body={0: body},
            docinfo=bindata(),
            assets={"BinData/BIN0001.png": b""},
        ),
        strict=True,
    )
    assert doc.headers[0].image_seq == 0
    assert doc.images[0].image_seq == 1


def test_hyperlink_can_span_body_paragraphs(tmp_path):
    field = control("%hlk") + bytes(5) + string("https://example.com;1;0;0;") + bytes(4)
    first = paragraph(anchor("%hlk", 3) + "first\r".encode("utf-16le")) + record(
        71, field, 1
    )
    second = paragraph(
        "second".encode("utf-16le")
        + anchor("%hlk", 4)
        + " outside\r".encode("utf-16le")
    )
    doc = openhanji.open(
        make_hwp(tmp_path / "a.hwp", body={0: first + second}), strict=True
    )
    assert (
        next(r for r in doc.paragraphs[0].runs if r.text).href == "https://example.com"
    )
    assert [(r.text, r.href) for r in doc.paragraphs[1].runs if r.text] == [
        ("second", "https://example.com"),
        (" outside", None),
    ]


@pytest.mark.parametrize(
    "shape,expected",
    list(enumerate("3 ③ III iii C c Ⓒ ⓒ 다 ㉰ ㄷ ㉢ 삼 三 ㊂ 병 丙".split()))
    + [(128, "‡"), (129, "★★★")],
)
def test_native_automatic_number_formats_and_decorations(tmp_path, shape, expected):
    payload = control("atno") + struct.pack(
        "<I4H", (shape << 4) | 1, 3, 0x2605 if shape == 129 else 0, 40, 41
    )
    body = paragraph(
        "before".encode("utf-16le") + anchor("atno", 18) + "after\r".encode("utf-16le")
    ) + record(71, payload, 1)
    doc = openhanji.open(make_hwp(tmp_path / "number.hwp", body={0: body}), strict=True)
    text = f"before({expected})after"
    assert doc.paragraphs[0].text == text
    assert doc.to_text() == text
    assert doc.to_markdown() == text
    rich = json.loads(doc.to_json(schema_version=2))
    assert "".join(r["text"] for r in rich["nodes"][0]["runs"]) == text
    assert doc.report.status == "complete"


@pytest.mark.parametrize("shape,value", [(0, 0), (0, 65535)])
def test_native_decimal_automatic_number_boundaries(tmp_path, shape, value):
    payload = control("atno") + struct.pack("<I4H", shape << 4, value, 0, 0, 0)
    body = paragraph(anchor("atno", 18) + "\r".encode("utf-16le")) + record(
        71, payload, 1
    )
    doc = openhanji.open(make_hwp(tmp_path / "number.hwp", body={0: body}), strict=True)
    assert doc.to_text() == str(value)


@pytest.mark.parametrize("shape", [17, 129, 255])
def test_unknown_automatic_number_formats_remain_explicit(tmp_path, shape):
    payload = control("atno") + struct.pack("<I4H", shape << 4, 3, 0, 0, 0)
    body = paragraph(
        "left".encode("utf-16le") + anchor("atno", 18) + "right\r".encode("utf-16le")
    ) + record(71, payload, 1)
    path = make_hwp(tmp_path / "number.hwp", body={0: body})
    doc = openhanji.open(path)
    assert doc.to_text() == "leftright"
    assert doc.report.status == "partial"
    with pytest.raises(openhanji.UnknownRecordError, match="automatic number format"):
        openhanji.open(path, strict=True)


@pytest.mark.parametrize("tail", [b"", struct.pack("<3H", 0, 0xD800, 0)])
def test_invalid_automatic_number_decoration_is_rejected(tmp_path, tail):
    payload = control("atno") + struct.pack("<IH", 0, 1) + tail
    body = paragraph(anchor("atno", 18) + "\r".encode("utf-16le")) + record(
        71, payload, 1
    )
    with pytest.raises(openhanji.CorruptedFileError):
        openhanji.open(make_hwp(tmp_path / "number.hwp", body={0: body}))


@pytest.mark.parametrize("shape,value", [(128, 40), (129, 20)])
def test_native_symbol_number_expansion_respects_text_budget(tmp_path, shape, value):
    payload = control("atno") + struct.pack("<I4H", shape << 4, value, 0x2605, 0, 0)
    body = paragraph(anchor("atno", 18) + "\r".encode("utf-16le")) + record(
        71, payload, 1
    )
    path = make_hwp(tmp_path / "number.hwp", body={0: body})
    options = openhanji.ParseOptions(limits=openhanji.ResourceLimits(text_units=9))
    with pytest.raises(openhanji.NotSupportedError, match="label text unit limit"):
        openhanji.open(path, options=options)


def test_native_number_labels_share_paragraph_text_budget(tmp_path):
    payload = control("atno") + struct.pack("<I4H", 129 << 4, 10, 0x2605, 0, 0)
    body = paragraph(anchor("atno", 18) * 2 + "\r".encode("utf-16le"))
    body += record(71, payload, 1) * 2
    path = make_hwp(tmp_path / "number.hwp", body={0: body})
    options = openhanji.ParseOptions(limits=openhanji.ResourceLimits(text_units=18))
    with pytest.raises(
        openhanji.NotSupportedError, match="paragraph rendered text unit limit"
    ):
        openhanji.open(path, options=options)
