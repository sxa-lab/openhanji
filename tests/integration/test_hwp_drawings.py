import json

import pytest

import openhanji
from tests.helpers.hwp_fixtures import (
    anchor,
    bindata,
    drawing,
    make_hwp,
    paragraph,
    picture_component,
    shape_component,
    table,
    textbox_component,
)


def grouped_content(level=2):
    text = paragraph(
        "box before".encode("utf-16le")
        + anchor("tbl ")
        + "box after\r".encode("utf-16le"),
        level + 2,
    )
    nested = table(
        [(0, 0, 1, 1, paragraph("nested cell\r", level + 4))], 1, 1, level + 3
    )
    rect = textbox_component(text + nested, level + 1)
    return shape_component(
        "$con",
        picture_component(level=level + 1) + rect + picture_component(level=level + 1),
        level,
        root=level == 2,
    )


@pytest.mark.parametrize("compressed", [True, False])
def test_grouped_textbox_table_survives_all_exporters(tmp_path, compressed):
    body = paragraph(
        "start".encode("utf-16le") + anchor("gso ") + "end\r".encode("utf-16le")
    ) + drawing(grouped_content())
    doc = openhanji.open(
        make_hwp(
            tmp_path / "group.hwp",
            body={0: body},
            docinfo=bindata(),
            assets={"BinData/BIN0001.png": b""},
            compressed=compressed,
        ),
        strict=True,
    )
    assert len(doc.tables) == 1 and len(doc.images) == 2
    assert [b.width for b in doc.images] == [3600, 3600]
    assert doc.to_text() == "start\nbox before\nnested cell\nbox after\nend"
    for mode, key in [("flat", "body"), ("structured", "sections")]:
        data = json.loads(doc.to_json(mode=mode))
        blocks = data["body"] if mode == "flat" else data["sections"][0]["blocks"]
        assert sum(b["type"] == "table" for b in blocks) == 1
        assert (
            next(b for b in blocks if b["type"] == "table")["rows"][0]["cells"][0][
                "blocks"
            ][0]["text"]
            == "nested cell"
        )
    assert "<td><p>nested cell</p></td>" in doc.to_markdown()
    assert doc.to_text().count("nested cell") == 1
    assert all(i.caption is None for i in doc.images)


def test_textbox_without_image_and_group_inside_cell(tmp_path):
    rect = textbox_component(paragraph("text only\r", 3), 2, root=True)
    doc = openhanji.open(
        make_hwp(
            tmp_path / "box.hwp",
            body={
                0: paragraph(anchor("gso ") + "\r".encode("utf-16le")) + drawing(rect)
            },
        ),
        strict=True,
    )
    assert doc.to_text() == "text only"
    inner = paragraph(anchor("gso ") + "\r".encode("utf-16le"), 2) + drawing(
        grouped_content(4), 3
    )
    body = paragraph(anchor("tbl ") + "\r".encode("utf-16le")) + table(
        [(0, 0, 1, 1, inner)], 1, 1
    )
    doc = openhanji.open(
        make_hwp(
            tmp_path / "cell.hwp",
            body={0: body},
            docinfo=bindata(),
            assets={"BinData/BIN0001.png": b""},
        ),
        strict=True,
    )
    assert len(doc.tables) == 1 and not doc.images
    cell = doc.tables[0].rows[0].cells[0]
    assert len(cell.tables) == 1 and len(cell.images) == 2
    assert "nested cell" in cell.text


def test_nested_group_does_not_duplicate_table_or_text(tmp_path):

    inner = shape_component("$con", textbox_component(paragraph("deep\r", 5), 4), 3)
    outer = shape_component("$con", inner, 2, root=True)
    body = paragraph(anchor("gso ") + "\r".encode("utf-16le")) + drawing(outer)
    doc = openhanji.open(make_hwp(tmp_path / "deep.hwp", body={0: body}), strict=True)
    assert doc.to_text() == "deep"
    assert len(doc.paragraphs) == 1


def test_unknown_member_subtree_is_not_misassigned(tmp_path, caplog):
    unknown = shape_component("$ole", paragraph("hidden\r", 4), 3)
    group = shape_component(
        "$con", unknown + textbox_component(paragraph("visible\r", 4), 3), 2, root=True
    )
    body = paragraph(anchor("gso ") + "\r".encode("utf-16le")) + drawing(group)
    p = make_hwp(tmp_path / "unknown.hwp", body={0: body})
    assert openhanji.open(p).to_text() == "visible"
    assert "unsupported drawing member '$ole'" in caplog.text
    with pytest.raises(openhanji.UnknownRecordError):
        openhanji.open(p, strict=True)


def test_truncated_drawing_member_properties_fail(tmp_path):
    from tests.helpers.hwp_fixtures import control, record

    malformed = record(76, control("$rec") + bytes(28), 2) + paragraph("text\r", 3)
    body = paragraph(anchor("gso ") + "\r".encode("utf-16le")) + drawing(malformed)
    with pytest.raises(openhanji.CorruptedFileError):
        openhanji.open(make_hwp(tmp_path / "broken.hwp", body={0: body}))
