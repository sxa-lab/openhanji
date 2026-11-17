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


@pytest.mark.parametrize("sections", [None, (1,)])
def test_extended_memo_source_is_retained_once_in_first_selected_section(sections):
    doc = load_extended(sections=sections)
    assert doc.report.status == "partial"
    assert len(doc.sections[0].annotations) == 1
    annotation = doc.sections[0].annotations[0]
    assert annotation["type"] == "comment"
    assert annotation["source"] == "Contents/memoExtended.xml"
    assert annotation["source_ref"] == "/memosEx"
    assert 'parentId="3"' in annotation["xml"]
    assert all(not section.annotations for section in doc.sections[1:])
    expected = "section 0\nsection 1" if sections is None else "section 1"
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
