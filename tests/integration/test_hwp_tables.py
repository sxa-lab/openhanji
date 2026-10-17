import json

import pytest

import openhanji
from openhanji.exceptions import CorruptedFileError
from tests.helpers.hwp_fixtures import anchor, make_hwp, paragraph, table


def test_table_ownership_and_reading_order(tmp_path):
    p = make_hwp(
        tmp_path / "table.hwp",
        body={
            0: paragraph(
                "before".encode("utf-16le")
                + anchor("tbl ")
                + "after\r".encode("utf-16le")
            )
            + table(
                [
                    (0, 0, 1, 1, paragraph("A\r", 2)),
                    (1, 0, 1, 1, paragraph("B\r", 2)),
                    (0, 1, 1, 1, paragraph("C\r", 2)),
                    (1, 1, 1, 1, paragraph("D\r", 2)),
                ],
                2,
                2,
            )
        },
    )
    doc = openhanji.open(p, strict=True)
    assert doc.to_text() == "before\nA\tB\nC\tD\nafter"
    assert [p.text for p in doc.paragraphs] == ["before", "after"]
    assert len(doc.tables) == 1
    assert "<td><p>A</p></td>" in doc.to_markdown()
    assert "<th>" not in doc.to_markdown()


def test_nested_and_merged_cells(tmp_path):
    nested = paragraph(anchor("tbl ") + "\r".encode("utf-16le"), 2) + table(
        [(0, 0, 1, 1, paragraph("nested\r", 4))], 1, 1, 3
    )
    body = paragraph(anchor("tbl ") + "\r".encode("utf-16le")) + table(
        [
            (0, 0, 2, 1, paragraph("span\r", 2)),
            (0, 1, 1, 1, nested),
            (1, 1, 1, 1, paragraph("end\r", 2)),
        ],
        2,
        2,
    )
    doc = openhanji.open(make_hwp(tmp_path / "nested.hwp", body={0: body}), strict=True)
    assert len(doc.tables) == 1
    assert len(doc.tables[0].rows[1].cells[0].tables) == 1
    assert doc.to_text().count("nested") == 1
    assert "<table>" in doc.to_markdown() and 'colspan="2"' in doc.to_markdown()
    assert json.loads(doc.to_json())["body"][0]["rows"][0]["cells"][0]["col_span"] == 2


@pytest.mark.parametrize(
    "cells",
    [
        [(0, 0, 2, 1, paragraph("bad\r", 2))],
        [(0, 0, 1, 1, paragraph("a\r", 2)), (0, 0, 1, 1, paragraph("b\r", 2))],
    ],
)
def test_invalid_cell_coordinates_fail(tmp_path, cells):
    body = paragraph(anchor("tbl ") + "\r".encode("utf-16le")) + table(cells, 1, 1)
    with pytest.raises(CorruptedFileError):
        openhanji.open(make_hwp(tmp_path / "bad.hwp", body={0: body}))


def test_row_span_with_multi_paragraph_and_empty_cells(tmp_path):
    body = paragraph(anchor("tbl ") + "\r".encode("utf-16le")) + table(
        [
            (0, 0, 1, 2, paragraph("row label\r", 2)),
            (1, 0, 1, 1, paragraph("first\r", 2) + paragraph("second\r", 2)),
            (1, 1, 1, 1, paragraph("\r", 2)),
        ],
        2,
        2,
    )
    doc = openhanji.open(
        make_hwp(tmp_path / "rowspan.hwp", body={0: body}), strict=True
    )
    assert doc.tables[0].rows[0].cells[0].row_span == 2
    assert len(doc.tables[0].rows[0].cells[1].paragraphs) == 2
    assert doc.tables[0].rows[1].cells[0].text == ""
    assert 'rowspan="2"' in doc.to_markdown()
    assert doc.to_text().count("row label") == 1
