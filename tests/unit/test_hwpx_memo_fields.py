import io
import json
import zipfile

import jsonschema
import pytest

import openhanji
from openhanji.exceptions import UnknownRecordError
from tests.unit.test_rich_document import SCHEMA


def load(*, strict=False, field_type="MEMO"):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr(
            "Contents/section0.xml",
            '<sec><p><run><ctrl><fieldBegin id="7" type="'
            + field_type
            + '"><parameters><stringParam name="Author">Writer</stringParam>'
            "</parameters></fieldBegin></ctrl><t>anchored text</t>"
            '<ctrl><fieldEnd beginIDRef="7"/></ctrl></run></p></sec>',
        )
    return openhanji.open(data.getvalue(), strict=strict)


def test_memo_field_retains_source_and_reports_unsupported_comment_semantics():
    doc = load()
    assert doc.report.status == "partial"
    assert doc.to_text() == "anchored text"
    annotation = doc.sections[0].annotations[0]
    assert annotation["type"] == "comment"
    assert annotation["element_type"] == "fieldBegin"
    assert annotation["attributes"] == {"id": "7", "type": "MEMO"}
    assert annotation["source_ref"] == "/sec/p[0]/run[0]/ctrl[0]/fieldBegin[0]"
    assert "Writer" in annotation["xml"]
    field = doc.sections[0].blocks[0].runs[0].semantic
    assert field["field_type"] == "MEMO"
    assert field["parameters"][0]["value"] == "Writer"
    jsonschema.validate(json.loads(doc.to_json(schema_version=2)), SCHEMA)


def test_strict_mode_rejects_unsupported_memo_field():
    with pytest.raises(UnknownRecordError):
        load(strict=True)


def test_generic_field_is_not_misclassified_as_a_comment():
    doc = load(strict=True, field_type="DATE")
    assert doc.report.status == "complete"
    assert doc.sections[0].annotations == []
    assert doc.to_text() == "anchored text"


def load_extended(*, strict=False, sections=None, malformed=False):
    from openhanji.options import ParseOptions

    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        for index in range(2):
            archive.writestr(
                f"Contents/section{index}.xml",
                f"<sec><p><run><t>section {index}</t></run></p></sec>",
            )
        archive.writestr(
            "Contents/memoExtended.xml",
            "<memosEx>"
            if malformed
            else '<memosEx><memo id="7" parentId="3"/></memosEx>',
        )
    return openhanji.open(
        data.getvalue(), options=ParseOptions(strict=strict, sections=sections)
    )


@pytest.mark.parametrize("sections", [None, (1,), (0, 1)])
def test_extended_memo_source_is_retained_once_in_first_selected_section(sections):
    doc = load_extended(sections=sections)
    assert doc.report.status == ("complete" if sections == (1,) else "partial")
    assert len(doc.sections[0].annotations) == 1
    annotation = doc.sections[0].annotations[0]
    assert annotation["type"] == "comment"
    assert annotation["source"] == "Contents/memoExtended.xml"
    assert annotation["source_ref"] == "/memosEx"
    assert 'parentId="3"' in annotation["xml"]
    if sections != (1,):
        (issue,) = doc.report.diagnostics
        assert "both memo and parent" in issue.message
        assert issue.source_location["xml_path"] == "/memosEx/memo[0]"
    assert all(not section.annotations for section in doc.sections[1:])
    expected = "section 1" if sections == (1,) else "section 0\nsection 1"
    assert doc.to_text() == expected
    jsonschema.validate(json.loads(doc.to_json(schema_version=2)), SCHEMA)


def test_strict_mode_rejects_extended_memo_semantics():
    with pytest.raises(UnknownRecordError):
        load_extended(strict=True)


def test_malformed_extended_memo_reports_partial_without_losing_body():
    from openhanji.exceptions import CorruptedFileError

    doc = load_extended(malformed=True)
    assert doc.report.status == "partial"
    assert doc.to_text() == "section 0\nsection 1"
    with pytest.raises(CorruptedFileError):
        load_extended(malformed=True, strict=True)


def test_cancellation_during_extended_memo_parse_closes_archive(tmp_path, monkeypatch):
    from openhanji.exceptions import ExtractionCancelledError
    from openhanji.parsers.hwpx import HwpxParser
    from openhanji.parsers.hwpx_support import BoundedXmlBuilder
    from tests.unit.test_hwpx_cancellation import capture_archives

    path = tmp_path / "memos.hwpx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "Contents/section0.xml", "<sec><p><run><t>body</t></run></p></sec>"
        )
        archive.writestr(
            "Contents/memoExtended.xml",
            "<memosEx>" + '<memo id="7" parentId="3"/>' * 4000 + "</memosEx>",
        )
    archives = capture_archives(monkeypatch)
    built = 0
    original = BoundedXmlBuilder.start

    def count_start(self, tag, attrs):
        nonlocal built
        built += 1
        return original(self, tag, attrs)

    monkeypatch.setattr(BoundedXmlBuilder, "start", count_start)
    parser = HwpxParser(cancelled=lambda: built >= 128)
    with pytest.raises(ExtractionCancelledError):
        parser.parse(path)
    assert built < 4000
    assert archives and all(archive.fp is None for archive in archives)
    parser.cancelled = None
    doc = parser.parse(path)
    assert doc.to_text() == "body"
    assert len(doc.sections[0].annotations) == 1


@pytest.mark.parametrize(
    "anchor, markdown",
    [("anchor", "anchor"), ("  literal *text*  ", r"  literal \*text\*  ")],
)
def test_memo_body_is_owned_by_field_without_changing_body_projection(anchor, markdown):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr(
            "Contents/section0.xml",
            '<sec><p><run><ctrl><fieldBegin id="7" type="MEMO">'
            "<subList><p><run><t>comment text</t></run></p></subList>"
            f"</fieldBegin></ctrl><t>{anchor}</t>"
            '<ctrl><fieldEnd beginIDRef="7"/></ctrl></run></p></sec>',
        )
    doc = openhanji.open(data.getvalue())
    field = doc.sections[0].blocks[0].runs[0]
    assert field.children[0].text == "comment text"
    assert field.semantic["field_type"] == "MEMO"
    assert doc.to_text() == anchor
    assert doc.to_markdown() == markdown
    assert doc.to_text(revision_view="original") == anchor
    visits = list(doc.walk())
    assert sum(getattr(v.node, "text", None) == "comment text" for v in visits) == 1
    jsonschema.validate(json.loads(doc.to_json(schema_version=2)), SCHEMA)
    assert doc.report.status == "complete"


def test_comment_inside_table_cell_is_owned_without_rendering_as_cell_text():
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr(
            "Contents/section0.xml",
            '<sec><p><run><tbl rowCnt="1" colCnt="1"><tr><tc>'
            '<cellAddr colAddr="0" rowAddr="0"/>'
            '<cellSpan colSpan="1" rowSpan="1"/><subList>'
            '<p><run><ctrl><fieldBegin id="7" type="MEMO"><subList>'
            "<p><run><t>private comment</t></run></p></subList>"
            "</fieldBegin></ctrl><t>cell text</t></run></p>"
            "<p><run><t>second paragraph</t></run></p>"
            "</subList></tc></tr></tbl></run></p></sec>",
        )
    doc = openhanji.open(data.getvalue())
    cell = doc.tables[0].rows[0].cells[0]
    assert cell.paragraphs[0].runs[0].children[0].text == "private comment"
    rendered = doc.to_markdown()
    assert "<table>" in rendered
    assert "cell text" in rendered and "second paragraph" in rendered
    assert "private comment" not in rendered
    assert "private comment" not in cell.text
    jsonschema.validate(json.loads(doc.to_json(schema_version=2)), SCHEMA)


def test_revision_views_keep_owned_comment_text_out_of_body_exports():
    from tests.unit.test_hwpx_revision_scopes import BEGIN, END, load

    doc = load(
        '<p><run><ctrl><fieldBegin id="7" type="MEMO"><subList>'
        "<p><run><t>private comment</t></run></p></subList>"
        "</fieldBegin></ctrl><t>visible</t>"
        f"<t>{BEGIN}removed{END}</t>"
        '<ctrl><fieldEnd beginIDRef="7"/></ctrl></run></p>'
    )
    before = doc.to_json(schema_version=2)
    for view, expected in [
        ("final", "visible"),
        ("original", "visibleremoved"),
        ("all", "visibleremoved"),
    ]:
        assert doc.to_text(revision_view=view) == expected
        assert doc.to_markdown(revision_view=view) == expected
    assert doc.to_json(schema_version=2) == before
    assert "private comment" in before


@pytest.mark.parametrize(
    "start,end,status",
    [
        (
            '<fieldBegin id="7" type="MEMO"/>',
            '<fieldEnd beginIDRef="007"/>',
            "resolved",
        ),
        ('<fieldBegin id="7" type="MEMO"/>', "", "missing"),
        (
            '<fieldBegin id="7" type="MEMO"/>',
            '<fieldEnd beginIDRef="7"/>' * 2,
            "ambiguous",
        ),
        (
            '<fieldBegin id="7" type="MEMO"/><fieldBegin id="07" type="DATE"/>',
            '<fieldEnd beginIDRef="7"/>',
            "ambiguous",
        ),
        ('<fieldBegin id="-1" type="MEMO"/>', '<fieldEnd beginIDRef="-1"/>', "invalid"),
    ],
)
def test_comment_anchor_links_require_unique_numeric_endpoints(start, end, status):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr(
            "Contents/section0.xml",
            f"<sec><p><run><ctrl>{start}</ctrl><t>anchor</t>"
            f"<ctrl>{end}</ctrl></run></p></sec>",
        )
    doc = openhanji.open(data.getvalue())
    annotation = next(a for a in doc.sections[0].annotations if a["type"] == "comment")
    assert annotation["anchor_status"] == status
    if status == "resolved":
        assert annotation["anchor_end_source"] == "Contents/section0.xml"
        assert annotation["anchor_end_ref"] == "/sec/p[0]/run[0]/ctrl[2]/fieldEnd[0]"
    else:
        assert "anchor_end_ref" not in annotation
    assert doc.to_text() == "anchor"


@pytest.mark.parametrize("cross_paragraph", [False, True])
def test_comment_anchor_does_not_link_into_nested_content(cross_paragraph):
    data = io.BytesIO()
    tail = (
        '</run></p><p><run><ctrl><fieldEnd beginIDRef="7"/></ctrl>'
        if cross_paragraph
        else (
            '<subList><p><run><ctrl><fieldEnd beginIDRef="7"/>'
            "</ctrl></run></p></subList>"
        )
    )
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr(
            "Contents/section0.xml",
            '<sec><p><run><ctrl><fieldBegin id="7" type="MEMO"/></ctrl><t>anchor</t>'
            + tail
            + "</run></p></sec>",
        )
    doc = openhanji.open(data.getvalue())
    annotation = next(a for a in doc.sections[0].annotations if a["type"] == "comment")
    assert annotation["anchor_status"] == ("resolved" if cross_paragraph else "missing")


def test_comment_endpoint_before_start_is_not_a_valid_anchor():
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr(
            "Contents/section0.xml",
            '<sec><p><run><ctrl><fieldEnd beginIDRef="7"/>'
            '<fieldBegin id="7" type="MEMO"/></ctrl><t>body</t></run></p></sec>',
        )
    doc = openhanji.open(data.getvalue())
    annotation = next(a for a in doc.sections[0].annotations if a["type"] == "comment")
    assert annotation["anchor_status"] == "conflicting"
    assert "anchor_end_ref" not in annotation
