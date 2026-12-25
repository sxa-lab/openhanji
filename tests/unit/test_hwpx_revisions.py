"""Parser integration for balanced intra-text HWPX revision ranges."""

import io
import zipfile

import pytest

import openhanji
from openhanji.exceptions import UnknownRecordError


def load(content, *, strict=False):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr(
            "Contents/section0.xml", f"<sec><p><run>{content}</run></p></sec>"
        )
    return openhanji.open(data.getvalue(), strict=strict)


BEGIN = '<insertBegin Id="1" TcId="8"/>'
END = '<insertEnd Id="1" TcId="8" paraend="false"/>'


def test_supported_intra_text_ranges_are_complete_and_keep_annotations():
    doc = load(f"<t>before {BEGIN}한😀{END} after</t>", strict=True)
    assert doc.to_text() == "before 한😀 after"
    assert doc.report.status == "complete"
    assert [(r.text, r.revision) for r in doc.paragraphs[0].runs] == [
        ("before ", None),
        ("한😀", {"ranges": [{"kind": "insert", "id": "1", "change_id": "8"}]}),
        (" after", None),
    ]
    annotations = doc.sections[0].annotations
    assert [a["element_type"] for a in annotations] == ["insertBegin", "insertEnd"]
    assert annotations[0]["attributes"] == {"Id": "1", "TcId": "8"}
    assert "insertBegin" in annotations[0]["xml"]


def test_nested_ranges_keep_all_active_revisions():
    doc = load(
        f'<t>{BEGIN}outer<deleteBegin Id="2" TcId="9"/>inner'
        f'<deleteEnd Id="2" TcId="9"/>tail{END}</t>',
        strict=True,
    )
    assert [r.text for r in doc.paragraphs[0].runs] == ["outer", "inner", "tail"]
    assert [r["kind"] for r in doc.paragraphs[0].runs[1].revision["ranges"]] == [
        "insert",
        "delete",
    ]
    assert doc.report.status == "complete"


def test_supported_revision_keeps_native_inline_separators():
    doc = load(f"<t>{BEGIN}a<tab/>b<lineBreak/>c<nbSpace/>d<fwSpace/>e{END}</t>")
    assert doc.to_text() == "a\tb\nc\u00a0d\u3000e"
    assert all(r.revision for r in doc.paragraphs[0].runs)


@pytest.mark.parametrize(
    "content",
    [
        f"<t>{BEGIN}unclosed</t>",
        f'<t>{BEGIN}mismatch<insertEnd Id="2" TcId="8"/></t>',
        f'<t>{BEGIN}paragraph<insertEnd Id="1" TcId="8" paraend="true"/>tail</t>',
        f"<t>{BEGIN}before<unknown/>after{END}</t>",
    ],
)
def test_unsupported_ranges_keep_fallback_text_and_report_partial(content):
    doc = load(content)
    assert doc.to_text()
    assert all(r.revision is None for r in doc.paragraphs[0].runs)
    assert doc.report.status == "partial"
    assert doc.sections[0].annotations
    with pytest.raises(UnknownRecordError):
        load(content, strict=True)


def test_cross_element_insert_preserves_source_and_original_view():
    doc = load(f"<t>before{BEGIN}first</t><t>second{END}after</t>")
    assert doc.to_text() == "beforefirstsecondafter"
    assert doc.to_text(revision_view="original") == "beforeafter"
    assert doc.report.status == "complete"


def test_markers_outside_text_remain_explicitly_unsupported():
    doc = load(f"{BEGIN}<t>value</t>{END}")
    assert doc.to_text() == "value"
    assert doc.report.status == "partial"
    with pytest.raises(UnknownRecordError):
        load(f"{BEGIN}<t>value</t>{END}", strict=True)


def test_empty_supported_range_retains_source_boundaries_without_fake_runs():
    doc = load(f"<t>{BEGIN}{END}</t>", strict=True)
    assert doc.to_text() == ""
    assert len(doc.sections[0].annotations) == 2
    assert doc.report.status == "complete"


def test_revision_chunks_preserve_hyperlink_scope():
    doc = load(
        '<ctrl><fieldBegin type="HYPERLINK" id="link"><parameters>'
        '<stringParam name="Path">https://example.com</stringParam>'
        "</parameters></fieldBegin></ctrl>"
        f"<t>before{BEGIN}new{END}after</t>"
        '<ctrl><fieldEnd beginIDRef="link"/></ctrl><t>outside</t>',
        strict=True,
    )
    runs = [run for run in doc.paragraphs[0].runs if run.text]
    assert [run.href for run in runs] == ["https://example.com"] * 3 + [None]
    assert runs[1].revision["ranges"][0]["kind"] == "insert"


def test_parser_projections_distinguish_original_final_and_all():
    doc = load(
        '<t>before<deleteBegin Id="2" TcId="9"/>old'
        f'<deleteEnd Id="2" TcId="9"/>{BEGIN}new{END}after</t>',
        strict=True,
    )
    assert doc.to_text(revision_view="all") == "beforeoldnewafter"
    assert doc.to_text(revision_view="original") == "beforeoldafter"
    assert doc.to_text(revision_view="final") == "beforenewafter"
    assert doc.to_markdown(revision_view="original") == "beforeoldafter"
    assert doc.to_markdown(revision_view="final") == "beforenewafter"
