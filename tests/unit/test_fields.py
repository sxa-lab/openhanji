import zipfile

import pytest

from openhanji.exceptions import UnknownRecordError
from openhanji.parsers.hwpx import HwpxParser


def document(tmp_path, paragraphs, strict=False):
    path = tmp_path / "fields.hwpx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("Contents/section0.xml", "<sec>" + paragraphs + "</sec>")
    return HwpxParser(strict=strict).parse(path)


def p(content):
    return "<p><run>" + content + "</run></p>"


def test_nested_cross_paragraph_fields_and_exact_parameters(tmp_path):
    doc = document(
        tmp_path,
        p(
            '<ctrl><fieldBegin id="a" type="FORMULA" name="total">'
            '<parameters><stringParam name="Command">  SUM(A1:A3)  </stringParam>'
            '<integerParam name="Flag">01</integerParam>'
            '</parameters></fieldBegin></ctrl>'
            '<t>cached</t><ctrl><fieldBegin id="b" type="BOOKMARK"/></ctrl>'
        )
        + p(
            '<t>inner</t><ctrl><fieldEnd beginIDRef="b"/></ctrl>'
            '<t>outer</t><ctrl><fieldEnd beginIDRef="a"/></ctrl>'
        ),
        strict=True,
    )
    markers = [
        run.semantic for para in doc.paragraphs for run in para.runs if run.semantic
    ]
    assert [(m["type"], m["field_id"]) for m in markers] == [
        ("field_start", "a"),
        ("field_start", "b"),
        ("field_end", "b"),
        ("field_end", "a"),
    ]
    assert markers[0]["field_type"] == "FORMULA"
    assert markers[0]["name"] == "total"
    assert markers[0]["instruction"] == "  SUM(A1:A3)  "
    assert [param["value"] for param in markers[0]["parameters"]] == [
        "  SUM(A1:A3)  ",
        "01",
    ]
    assert [para.text for para in doc.paragraphs] == ["cached", "innerouter"]
    assert doc.report.status == "complete"
    assert all(
        "".join(run.text for run in para.runs) == para.text for para in doc.paragraphs
    )


def test_empty_field_boundaries_survive_as_empty_paragraphs(tmp_path):
    doc = document(
        tmp_path,
        p('<fieldBegin id="0" type="FORMULA" instruction="1+1"/>')
        + p('<fieldEnd beginIDRef="0"/>'),
    )
    assert len(doc.paragraphs) == 2
    assert [para.text for para in doc.paragraphs] == ["", ""]
    assert doc.paragraphs[0].runs[0].semantic["instruction"] == "1+1"


def test_hyperlink_markers_keep_region_state(tmp_path):
    doc = document(
        tmp_path,
        p(
            '<ctrl><fieldBegin id="h" type="HYPERLINK"><parameters>'
            '<stringParam name="Path">https://example.com</stringParam>'
            "</parameters></fieldBegin></ctrl><t>one</t>"
        )
        + p('<t>two</t><ctrl><fieldEnd beginIDRef="h"/></ctrl><t>three</t>'),
    )
    text_runs = [run for para in doc.paragraphs for run in para.runs if run.text]
    assert [(run.text, run.href) for run in text_runs] == [
        ("one", "https://example.com"),
        ("two", "https://example.com"),
        ("three", None),
    ]


def test_unknown_control_diagnostic(tmp_path):
    doc = document(tmp_path, p("<ctrl><futureControl/></ctrl><t>text</t>"))
    assert doc.report.status == "partial"
    with pytest.raises(UnknownRecordError):
        document(tmp_path, p("<ctrl><futureControl/></ctrl>"), strict=True)


@pytest.mark.parametrize("control_type", ["colPr", "pageHiding"])
def test_column_layout_control_preserved_without_rendering_claim(
    tmp_path, control_type
):
    doc = document(
        tmp_path,
        p(
            f'<ctrl><{control_type} colCount="2"><colSz width="100"/>'
            f'</{control_type}></ctrl>'
        ),
        strict=True,
    )
    control = next(doc.walk()).node.runs[0].semantic
    assert control["type"] == "layout_control"
    assert control["attributes"] == {"colCount": "2"}
    assert "colSz" in control["xml"]
    assert "openhanji" not in control["xml"]
    assert doc.report.status == "complete"


def test_unknown_control_preserves_opaque_xml(tmp_path):
    doc = document(tmp_path, p('<ctrl><futureControl value="raw"/></ctrl>'))
    control = next(doc.walk()).node.runs[0].semantic
    assert control["type"] == "unknown_control"
    assert control["attributes"] == {"value": "raw"}
    assert "futureControl" in control["xml"]
