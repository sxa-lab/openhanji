import io
import json
import xml.etree.ElementTree as ET
import zipfile

import jsonschema
import pytest
from click.testing import CliRunner

import openhanji
from openhanji.cli import main
from openhanji.exceptions import NotSupportedError, UnknownRecordError
from openhanji.parsers.hwpx import HwpxParser
from openhanji.revisions import split_revision_scope
from tests.unit.test_rich_document import SCHEMA

BEGIN = '<deleteBegin Id="1" TcId="8"/>'
END = '<deleteEnd Id="1" TcId="8" paraend="false"/>'


def load(xml, *, strict=False):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("Contents/section0.xml", f"<sec>{xml}</sec>")
    return openhanji.open(data.getvalue(), strict=strict)


def test_delete_range_across_text_elements_preserves_source_and_views():
    doc = load(
        f"<p><run><t>before{BEGIN}old</t><t>middle</t><t>last{END}after</t></run></p>",
        strict=True,
    )
    assert doc.to_text() == "beforeafter"
    assert doc.to_text(revision_view="original") == "beforeoldmiddlelastafter"
    assert doc.to_text(revision_view="all") == "beforeoldmiddlelastafter"
    assert doc.paragraphs[0].text == "beforeoldmiddlelastafter"
    assert doc.report.status == "complete"


@pytest.mark.parametrize("kind", ["insert", "delete"])
def test_whole_table_revision_keeps_source_and_projects_owned_object(kind):
    table = (
        '<tbl rowCnt="1" colCnt="1"><tr><tc><subList><p><run>'
        "<t>owned cell</t></run></p></subList></tc></tr></tbl>"
    )
    doc = load(
        f'<p><run><t>before<{kind}Begin Id="1" TcId="8"/></t>'
        + table
        + f'<t><{kind}End Id="1" TcId="8" paraend="false"/>after</t></run></p>',
        strict=True,
    )
    before = doc.to_json(schema_version=2)
    assert len(doc.tables) == 1
    assert "owned cell" in doc.to_text(revision_view="all")
    hidden = "final" if kind == "delete" else "original"
    visible = "original" if kind == "delete" else "final"
    assert "owned cell" not in doc.to_text(revision_view=hidden)
    assert "owned cell" not in doc.to_markdown(revision_view=hidden)
    assert "owned cell" in doc.to_text(revision_view=visible)
    annotation = next(
        a for a in doc.sections[0].annotations if a["element_type"] == "object_range"
    )
    assert annotation["source_ref"] == doc.tables[0].source_ref
    assert annotation["ranges"][0]["kind"] == kind
    assert doc.to_json(schema_version=2) == before
    jsonschema.validate(json.loads(before), SCHEMA)


def test_table_revision_ownership_does_not_cross_sections_or_enter_cells():
    table = (
        "<tbl><tr><tc><subList><p><run><t>cell</t></run></p></subList></tc></tr></tbl>"
    )
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr(
            "Contents/section0.xml",
            f"<sec><p><run><t>{BEGIN}</t>{table}<t>{END}</t></run></p></sec>",
        )
        archive.writestr(
            "Contents/section1.xml",
            "<sec><p><run><t/><tbl><tr><tc><p><run><t>retained</t></run></p>"
            "</tc></tr></tbl><t/></run></p></sec>",
        )
    doc = openhanji.open(data.getvalue(), strict=True)
    assert doc.tables[0].source_ref == doc.tables[1].source_ref
    assert doc.to_text() == "retained"
    assert "cell" in doc.to_text(revision_view="original")
    assert len(doc._revision_projection("final").tables) == 1


def test_unclosed_object_revision_does_not_leave_partial_filtering_metadata():
    xml = (
        f"<p><run><t>{BEGIN}</t><tbl><tr><tc><p><run><t>retained</t>"
        "</run></p></tc></tr></tbl></run></p>"
    )
    doc = load(xml)
    assert "retained" in doc.to_text()
    assert not any(
        a.get("element_type") == "object_range" for a in doc.sections[0].annotations
    )
    assert doc.report.status == "partial"
    with pytest.raises(UnknownRecordError):
        load(xml, strict=True)


def test_overlapping_insert_and_delete_history_keeps_each_active_range():
    doc = load(
        '<p><run><t>201<insertBegin Id="1" TcId="18"/>8'
        '<insertEnd Id="1" TcId="18" paraend="0"/>'
        '<deleteBegin Id="2" TcId="20"/>7'
        '<deleteEnd Id="2" TcId="20" paraend="0"/>. '
        '<insertBegin Id="3" TcId="18"/><deleteBegin Id="4" TcId="194"/>4'
        '<insertEnd Id="3" TcId="18" paraend="0"/>3'
        '<deleteEnd Id="4" TcId="194" paraend="0"/>'
        '<insertBegin Id="5" TcId="195"/>6'
        '<insertEnd Id="5" TcId="195" paraend="0"/></t></run></p>',
        strict=True,
    )
    assert doc.to_text() == "2018. 6"
    assert doc.to_text(revision_view="original") == "2017. 3"
    assert doc.to_text(revision_view="all") == "20187. 436"
    overlap = next(run for run in doc.paragraphs[0].runs if run.text == "4")
    assert [r["kind"] for r in overlap.revision["ranges"]] == ["insert", "delete"]


@pytest.mark.parametrize("paraend,second_kind", [("1", "insert"), ("0", "delete")])
def test_unverified_crossings_keep_unfiltered_source(paraend, second_kind):
    xml = (
        f'<p><run><t>{BEGIN}first<{second_kind}Begin Id="2" TcId="9"/>both'
        f'<deleteEnd Id="1" TcId="8" paraend="{paraend}"/>last'
        f'<{second_kind}End Id="2" TcId="9" paraend="0"/></t></run></p>'
    )
    doc = load(xml)
    assert doc.to_text() == "firstbothlast"
    assert doc.report.status == "partial"
    with pytest.raises(UnknownRecordError):
        load(xml, strict=True)


def test_late_marker_outside_text_invalidates_earlier_revision_metadata():
    doc = load(f"<p><run><t>{BEGIN}old{END}</t>{BEGIN}<t>tail</t></run></p>")
    assert doc.to_text() == "oldtail"
    assert all(run.revision is None for run in doc.paragraphs[0].runs)
    assert doc.report.status == "partial"


def test_delete_range_across_formatted_runs_keeps_font_and_hyperlink(tmp_path):
    path = tmp_path / "formatted.hwpx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "Contents/section0.xml",
            '<sec><p><run charPrIDRef="1"><ctrl><fieldBegin type="HYPERLINK" '
            'id="link"><parameters><stringParam name="Path">https://example.com'
            "</stringParam></parameters></fieldBegin></ctrl>"
            f'<t>before{BEGIN}first</t></run><run charPrIDRef="2">'
            f'<t>second{END}after</t><ctrl><fieldEnd beginIDRef="link"/>'
            "</ctrl><t>outside</t></run></p></sec>",
        )
    with zipfile.ZipFile(path, "a") as archive:
        archive.writestr(
            "Contents/header.xml",
            '<head><charPr id="1" bold="1"/><charPr id="2" italic="1"/></head>',
        )
    doc = HwpxParser(strict=True).parse(path)
    runs = [r for r in doc.paragraphs[0].runs if r.text]
    assert [r.text for r in runs] == ["before", "first", "second", "after", "outside"]
    assert [r.bold for r in runs] == [True, True, False, False, False]
    assert [r.italic for r in runs] == [False, False, True, True, True]
    assert [r.href for r in runs] == ["https://example.com"] * 4 + [None]
    assert [bool(r.revision) for r in runs] == [False, True, True, False, False]
    assert doc.to_text() == "beforeafteroutside"
    assert doc.to_markdown() == (
        "[**before**](https://example.com)[_after_](https://example.com)_outside_"
    )


def test_nested_insert_delete_across_runs_keeps_outer_to_inner_ranges():
    doc = load(
        '<p><run><t><insertBegin Id="2" TcId="9"/>new'
        f"{BEGIN}removed</t></run><run><t>also{END}tail"
        '<insertEnd Id="2" TcId="9"/></t></run></p>',
        strict=True,
    )
    assert doc.to_text() == "newtail"
    assert doc.to_text(revision_view="original") == ""
    assert doc.to_text(revision_view="all") == "newremovedalsotail"
    runs = doc.paragraphs[0].runs
    assert [r["kind"] for r in runs[2].revision["ranges"]] == ["insert", "delete"]
    assert [a["element_type"] for a in doc.sections[0].annotations] == [
        "insertBegin",
        "deleteBegin",
        "deleteEnd",
        "insertEnd",
    ]


def test_unicode_separators_and_empty_range_preserve_exact_source():
    doc = load(
        f"<p><run><t>한😀{BEGIN}</t></run><run><t>a<tab/>b<lineBreak/>"
        f"c<nbSpace/>d<fwSpace/>e{END}é</t><t>{BEGIN}</t><t>{END}</t>"
        "</run></p>",
        strict=True,
    )
    assert doc.to_text() == "한😀é"
    assert doc.to_text(revision_view="all") == "한😀a\tb\nc\u00a0d\u3000eé"
    assert len(doc.sections[0].annotations) == 4


@pytest.mark.parametrize(
    "region", ["body", "cell", "header", "footer", "note", "drawing", "caption"]
)
def test_revision_scope_is_supported_in_each_independent_owner(region):
    content = f"<p><run><t>base{BEGIN}old</t><t>tail{END}new</t></run></p>"
    if region == "cell":
        content = f"<tbl><tr><tc><subList>{content}</subList></tc></tr></tbl>"
    elif region in {"header", "footer"}:
        content = (
            f"<p><run><ctrl><{region}><subList>{content}"
            f"</subList></{region}></ctrl></run></p>"
        )
    elif region == "note":
        content = (
            f"<p><run><ctrl><footNote><subList>{content}"
            "</subList></footNote></ctrl></run></p>"
        )
    elif region == "drawing":
        content = f"<rect><drawText><subList>{content}</subList></drawText></rect>"
    elif region == "caption":
        content = f"<rect><caption><subList>{content}</subList></caption></rect>"
    doc = load(content, strict=True)
    before = doc.to_json(schema_version=2)
    assert "basenew" in doc.to_text()
    assert "baseoldtailnew" in doc.to_text(revision_view="original")
    assert "old" not in doc.to_markdown()
    assert "oldtail" in doc.to_markdown(revision_view="all")
    jsonschema.validate(json.loads(before), SCHEMA)
    assert doc.to_json(schema_version=2) == before


@pytest.mark.parametrize(
    "ending",
    [
        '<deleteEnd Id="2" TcId="8"/>',
        '<deleteEnd Id="1" TcId="9"/>',
        '<deleteEnd Id="1" TcId="8" paraend="true"/>tail',
        '<deleteEnd Id="1" TcId="8" paraend="FALSE"/>',
        '<deleteEnd Id="-1" TcId="8"/>',
        '<deleteEnd Id="1" TcId="8">unexpected</deleteEnd>',
        "",
    ],
)
def test_late_invalid_endpoint_falls_back_for_the_entire_paragraph(ending):
    content = (
        f"<p><run><t>{BEGIN}first{END}</t><t>{BEGIN}second</t>"
        f"<t>last{ending}</t></run></p>"
    )
    doc = load(content)
    assert doc.to_text() == "firstsecondlast" + (
        "tail" if ending.endswith("tail") else ""
    )
    if "unexpected" in ending:
        assert "unexpected" in doc.sections[0].annotations[-1]["xml"]
    assert all(r.revision is None for r in doc.paragraphs[0].runs)
    assert doc.report.status == "partial"
    with pytest.raises(UnknownRecordError):
        load(content, strict=True)


def test_cross_paragraph_ranges_remain_unsupported_without_state_leakage():
    content = (
        f"<p><run><t>before{BEGIN}first</t></run></p>"
        f"<p><run><t>second{END}after</t></run></p>"
        f"<p><run><t>{BEGIN}valid</t><t>range{END}last</t></run></p>"
    )
    doc = load(content)
    assert doc.to_text() == "beforefirst\nsecondafter\nlast"
    assert [p.text for p in doc.paragraphs] == [
        "beforefirst",
        "secondafter",
        "validrangelast",
    ]
    assert doc.report.status == "partial"
    with pytest.raises(UnknownRecordError):
        load(content, strict=True)


def test_cell_boundaries_do_not_pair_duplicate_revision_ids():
    content = (
        f"<tbl><tr><tc><p><run><t>{BEGIN}left</t></run></p></tc>"
        f"<tc><p><run><t>right{END}</t></run></p></tc>"
        f"<tc><p><run><t>{BEGIN}valid</t><t>range{END}tail</t></run></p></tc>"
        "</tr></tbl>"
    )
    doc = load(content)
    assert doc.to_text() == "left\tright\ttail"
    assert doc.report.status == "partial"


@pytest.mark.parametrize(
    "object_xml",
    [
        "<ctrl><footNote><subList><p><run><t>note</t></run></p></subList></footNote></ctrl>",
        "<rect><drawText><subList><p><run><t>box</t></run></p></subList></drawText></rect>",
        '<autoNum num="7"/>',
        "<lineBreak/>",
    ],
)
def test_structural_interruption_retains_unfiltered_source(object_xml):
    content = f"<p><run><t>{BEGIN}before</t>{object_xml}<t>after{END}</t></run></p>"
    doc = load(content)
    assert "before" in doc.to_text() and "after" in doc.to_text()
    assert doc.report.status == "partial"
    with pytest.raises(UnknownRecordError):
        load(content, strict=True)


def test_pure_scope_depth_limit_and_numeric_identifier_pairing():
    first = ET.fromstring('<t><insertBegin Id="01" TcId="08"/>x</t>')
    last = ET.fromstring('<t>y<insertEnd Id="1" TcId="8"/></t>')
    chunks = split_revision_scope([first, last], max_depth=1)
    assert chunks[id(last)] == [
        ("y", {"ranges": [{"kind": "insert", "id": "01", "change_id": "08"}]})
    ]
    nested = ET.fromstring('<t><insertBegin Id="2" TcId="8"/></t>')
    with pytest.raises(NotSupportedError, match="depth limit"):
        split_revision_scope([first, nested, last], max_depth=1)
    with pytest.raises(NotSupportedError, match="structural"):
        split_revision_scope([first, None, last])


def test_cli_cross_element_revision_views_and_source_json(tmp_path):
    path = tmp_path / "revision.hwpx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "Contents/section0.xml",
            f"<sec><p><run><t>base{BEGIN}old</t><t>tail{END}new</t></run></p></sec>",
        )
    runner = CliRunner()
    for fmt in ["text", "markdown"]:
        for view, expected in [
            ("final", "basenew"),
            ("original", "baseoldtailnew"),
            ("all", "baseoldtailnew"),
        ]:
            result = runner.invoke(
                main,
                [
                    "extract",
                    "--stdout",
                    str(path),
                    "--format",
                    fmt,
                    "--revision-view",
                    view,
                ],
            )
            assert result.exit_code == 0, result.output
            assert result.output.strip() == expected
    doc = openhanji.open(path)
    data = json.loads(doc.to_json(schema_version=2))
    assert data["nodes"][0]["text"] == "baseoldtailnew"
    jsonschema.validate(data, SCHEMA)


def test_parser_rejects_revision_depth_over_budget():
    from openhanji.options import ParseOptions, ResourceLimits

    begins = "".join(f'<insertBegin Id="{n}" TcId="8"/>' for n in range(9))
    ends = "".join(f'<insertEnd Id="{n}" TcId="8"/>' for n in reversed(range(9)))
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr(
            "Contents/section0.xml",
            f"<sec><p><run><t>{begins}x{ends}</t></run></p></sec>",
        )
    with pytest.raises(NotSupportedError, match="depth limit"):
        openhanji.open(
            data.getvalue(), options=ParseOptions(limits=ResourceLimits(depth=8))
        )


@pytest.mark.parametrize("failure", ["cancel", "callback"])
def test_revision_preflight_cancellation_clears_state_and_closes_archive(
    tmp_path, monkeypatch, failure
):
    import openhanji.parsers.hwpx as hwpx
    from openhanji.exceptions import ExtractionCancelledError
    from tests.unit.test_hwpx_cancellation import capture_archives

    path = tmp_path / "cancel.hwpx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "Contents/section0.xml",
            f"<sec><p><run><t>{BEGIN}start</t>"
            + "<t>middle</t>" * 300
            + f"<t>end{END}</t></run></p></sec>",
        )
    archives = capture_archives(monkeypatch)
    work = 0
    original = hwpx.split_revision_scope
    error = RuntimeError("application callback failure")

    def instrument(elements, *, max_depth, checkpoint, **options):
        def count_work():
            nonlocal work
            work += 1
            checkpoint()

        return original(elements, max_depth=max_depth, checkpoint=count_work, **options)

    def cancelled():
        if work >= 128:
            if failure == "callback":
                raise error
            return True
        return False

    monkeypatch.setattr(hwpx, "split_revision_scope", instrument)
    parser = HwpxParser(cancelled=cancelled)
    expected = RuntimeError if failure == "callback" else ExtractionCancelledError
    with pytest.raises(expected) as caught:
        parser.parse(path)
    if failure == "callback":
        assert caught.value is error
    assert 128 <= work < 256
    assert archives and all(a.fp is None for a in archives)
    assert parser._revision_chunks == {}
    parser.cancelled = None
    assert parser.parse(path).to_text() == ""
    assert parser._revision_chunks == {}


def test_section_selection_and_parser_reuse_do_not_retain_revision_state(tmp_path):
    from openhanji.options import ParseOptions

    path = tmp_path / "sections.hwpx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "Contents/section0.xml", f"<sec><p><run><t>{BEGIN}old</t></run></p></sec>"
        )
        archive.writestr(
            "Contents/section1.xml",
            f"<sec><p><run><t>{BEGIN}deleted</t><t>tail{END}kept</t></run></p></sec>",
        )
    selected = openhanji.open(path, options=ParseOptions(sections=(1,), strict=True))
    assert selected.to_text() == "kept"
    parser = HwpxParser()
    doc = parser.parse(path)
    assert doc.to_text() == "old\nkept"
    assert parser._revision_chunks == {}
    assert parser.parse(path).to_json(schema_version=2) == doc.to_json(schema_version=2)


def test_many_adjacent_ranges_keep_bounded_work_and_independent_chunks():
    count = 500
    text = ET.fromstring(f"<t>{(BEGIN + 'x' + END) * count}</t>")
    work = 0

    def checkpoint():
        nonlocal work
        work += 1

    chunks = split_revision_scope([text], max_depth=1, checkpoint=checkpoint)
    assert work == 2 * count + 1
    assert len(chunks[id(text)]) == count
    chunks[id(text)][0][1]["ranges"][0]["id"] = "changed"
    assert chunks[id(text)][1][1]["ranges"][0]["id"] == "1"


def test_unknown_revision_control_invalidates_other_ranges_in_paragraph():
    doc = load(f"<p><run><t>{BEGIN}old{END}</t><trackChange/><t>tail</t></run></p>")
    assert doc.to_text() == "oldtail"
    assert all(r.revision is None for r in doc.paragraphs[0].runs)
    assert doc.report.status == "partial"


def test_supported_revision_inside_transparent_wrapper_keeps_existing_behavior():
    doc = load(
        f"<p><run><wrapper><t>base{BEGIN}old{END}tail</t></wrapper></run></p>",
        strict=True,
    )
    assert doc.to_text() == "basetail"
    assert doc.report.status == "complete"


@pytest.mark.parametrize("kind", ["insert", "delete"])
def test_whole_picture_revision_preserves_source_caption_and_filters_object(kind):
    pic = (
        "<pic><caption><subList><p><run><t>stored caption</t></run></p>"
        "</subList></caption></pic>"
    )
    doc = load(
        f'<p><run><t>before<{kind}Begin Id="1" TcId="8"/></t>'
        + pic
        + f'<t><{kind}End Id="1" TcId="8" paraend="false"/>after</t></run></p>',
        strict=True,
    )
    before = doc.to_json(schema_version=2)
    hidden = "final" if kind == "delete" else "original"
    visible = "original" if kind == "delete" else "final"
    assert len(doc.images) == 1
    assert len(doc._revision_projection(hidden).images) == 0
    assert len(doc._revision_projection(visible).images) == 1
    assert "stored caption" not in doc.to_text(revision_view=hidden)
    assert "stored caption" in doc.to_text(revision_view=visible)
    assert "stored caption" not in doc.to_markdown(revision_view=hidden)
    assert doc.to_json(schema_version=2) == before
    jsonschema.validate(json.loads(before), SCHEMA)


def test_adjacent_duplicate_endpoint_preserves_outer_insertion():
    def source(gap):
        return (
            f'<p><run><t>A<insertBegin Id="2" TcId="9"/>{BEGIN}B{END}</t>'
            f'<t>{gap}{END}C<insertEnd Id="2" TcId="9"/>D</t></run></p>'
        )

    doc = load(source(""), strict=True)
    assert doc.to_text() == "ACD"
    assert doc.to_text(revision_view="original") == "AD"
    assert doc.to_text(revision_view="all") == "ABCD"
    with pytest.raises(UnknownRecordError):
        load(source("gap"), strict=True)
