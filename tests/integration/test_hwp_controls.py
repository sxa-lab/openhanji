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
    assert next(r for r in doc.paragraphs[0].runs if r.text).href == "https://example.com"
    assert [(r.text, r.href) for r in doc.paragraphs[1].runs if r.text] == [
        ("second", "https://example.com"),
        (" outside", None),
    ]
