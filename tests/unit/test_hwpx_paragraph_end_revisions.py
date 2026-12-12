import io
import json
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


def paragraph(text, *, kind="delete", field_id="1", end=True, merged=False):
    flag = ' merged="1"' if merged else ""
    marker_end = f'<{kind}End Id="{field_id}" TcId="8" paraend="1"/>' if end else ""
    return (
        f'<p{flag}><run><t><{kind}Begin Id="{field_id}" TcId="8"/>'
        f"{text}{marker_end}</t></run></p>"
    )


def load(content, *, strict=False):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("Contents/section0.xml", f"<sec>{content}</sec>")
    return openhanji.open(data.getvalue(), strict=strict)


def test_deleted_paragraph_break_joins_only_the_final_view():
    content = (
        '<p><run><t>before<deleteBegin Id="1" TcId="8"/>'
        'old<deleteEnd Id="1" TcId="8" paraend="1"/></t></run></p>'
        '<p merged="1"><run><t>after</t></run></p>'
    )
    doc = load(content, strict=True)
    assert doc.to_text() == "beforeafter"
    assert doc.to_text(revision_view="original") == "beforeold\nafter"
    assert doc.to_text(revision_view="all") == "beforeold\nafter"
    assert doc.to_markdown() == "beforeafter"
    assert [p.text for p in doc.sections[0].blocks] == ["beforeold", "after"]


def test_repeated_closed_endpoint_does_not_add_another_paragraph_break():
    content = (
        '<p><run><t>before<deleteBegin Id="1" TcId="8"/>old'
        '<deleteEnd Id="1" TcId="8" paraend="0"/></t></run>'
        '<run><t><deleteEnd Id="1" TcId="8" paraend="0"/>tail</t></run></p>'
        "<p><run><t>after</t></run></p>"
    )
    doc = load(content, strict=True)
    assert doc.to_text() == "beforetail\nafter"
    assert doc.to_text(revision_view="original") == "beforeoldtail\nafter"
    assert len(doc.sections[0].annotations) == 3


def test_inserted_paragraph_break_joins_only_the_original_view():
    doc = load(
        '<p><run><t>before<insertBegin Id="1" TcId="8"/>new'
        '<insertEnd Id="1" TcId="8" paraend="true"/></t></run></p>'
        '<p merged="1"><run><t>after</t></run></p>',
        strict=True,
    )
    assert doc.to_text() == "beforenew\nafter"
    assert doc.to_text(revision_view="original") == "beforeafter"
    assert doc.to_text(revision_view="all") == "beforenew\nafter"
    assert doc.to_markdown(revision_view="original") == "beforeafter"


def test_empty_boundary_paragraphs_join_as_a_chain_without_source_mutation():
    doc = load(
        '<p><run><t>first<deleteBegin Id="1" TcId="8"/>'
        '<deleteEnd Id="1" TcId="8" paraend="1"/></t></run></p>'
        + paragraph("", field_id="2", merged=True)
        + '<p merged="1"><run><t>last</t></run></p>',
        strict=True,
    )
    source = doc.to_json(schema_version=2)
    assert len(doc.sections[0].blocks) == 3
    assert doc.to_text() == "firstlast"
    assert doc.to_markdown() == "firstlast"
    assert doc.to_text(revision_view="original") == "first\nlast"
    assert doc.to_text(revision_view="all") == "first\nlast"
    data = json.loads(source)
    jsonschema.validate(data, SCHEMA)
    assert data["nodes"][1]["runs"][-1]["semantic"]["type"] == "paragraph_end"
    assert (
        data["nodes"][0]["runs"][-1]["semantic"]["next_source_ref"]
        == doc.sections[0].blocks[1].source_ref
    )
    assert doc.to_json(schema_version=2) == source
    assert len(json.loads(doc.to_json(mode="structured"))["sections"][0]["blocks"]) == 2


def test_merged_attribute_without_a_revision_does_not_join_paragraphs():
    doc = load(
        '<p><run><t>first</t></run></p><p merged="1"><run><t>last</t></run></p>',
        strict=True,
    )
    assert doc.to_text() == "first\nlast"


def test_paragraph_break_join_does_not_cross_sublists_in_one_cell():
    content = (
        "<tbl><tr><tc><subList><p><run><t>first"
        '<deleteBegin Id="1" TcId="8"/>'
        '<deleteEnd Id="1" TcId="8" paraend="1"/></t></run></p>'
        "</subList><subList>"
        "<p><run><t>next list</t></run></p></subList></tc></tr></tbl>"
    )
    doc = load(content, strict=True)
    assert doc.to_text() == "first\nnext list"


def test_paragraph_break_join_does_not_cross_cells_or_sections():
    content = (
        "<tbl><tr><tc>" + paragraph("old") + "</tc><tc>"
        "<p><run><t>next cell</t></run></p></tc></tr></tbl>"
    )
    doc = load(content, strict=True)
    assert doc.to_text() == "\tnext cell"
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr(
            "Contents/section0.xml",
            '<sec><p><run><t>first<deleteBegin Id="1" TcId="8"/>'
            '<deleteEnd Id="1" TcId="8" paraend="1"/></t></run></p></sec>',
        )
        archive.writestr(
            "Contents/section1.xml", "<sec><p><run><t>last</t></run></p></sec>"
        )
    doc = openhanji.open(data.getvalue(), strict=True)
    assert doc.to_text() == "first\nlast"


def test_structural_block_interrupts_paragraph_join():
    content = (
        '<p><run><t>first<deleteBegin Id="1" TcId="8"/>'
        '<deleteEnd Id="1" TcId="8" paraend="1"/></t></run></p>'
        "<tbl><tr><tc><p><run><t>cell</t></run></p></tc></tr></tbl>"
        "<p><run><t>last</t></run></p>"
    )
    doc = load(content, strict=True)
    assert doc.to_text() == "first\ncell\nlast"


def test_repeated_paragraph_end_marker_keeps_one_boundary():
    content = (
        '<p><run><t>first<deleteBegin Id="1" TcId="8"/>'
        '<deleteEnd Id="1" TcId="8" paraend="1"/></t></run>'
        '<run><t><deleteEnd Id="1" TcId="8" paraend="true"/></t></run></p>'
        "<p><run><t>last</t></run></p>"
    )
    doc = load(content, strict=True)
    assert doc.to_text() == "firstlast"
    assert (
        sum(
            (r.semantic or {}).get("type") == "paragraph_end"
            for r in doc.sections[0].blocks[0].runs
        )
        == 1
    )


@pytest.mark.parametrize(
    "region", ["cell", "header", "footer", "note", "drawing", "caption"]
)
def test_paragraph_break_projection_in_nested_owners_is_immutable(region):
    content = (
        '<p><run><t>first<deleteBegin Id="1" TcId="8"/>'
        '<deleteEnd Id="1" TcId="8" paraend="1"/></t></run></p>'
        '<p merged="1"><run><t>last</t></run></p>'
    )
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
    else:
        content = f"<rect><caption><subList>{content}</subList></caption></rect>"
    doc = load(content, strict=True)
    source = doc.to_json(schema_version=2)
    assert "firstlast" in doc.to_text()
    assert "firstlast" in doc.to_markdown()
    assert "firstlast" not in doc.to_text(revision_view="original")
    assert doc.to_json(schema_version=2) == source
    jsonschema.validate(json.loads(source), SCHEMA)


@pytest.mark.parametrize(
    "bad",
    [
        '<deleteEnd Id="77" TcId="8" paraend="1"/>',
        '<deleteBegin Id="1" TcId="8"/>old<deleteEnd Id="1" TcId="8" paraend="1"/>tail',
        '<deleteBegin Id="1" TcId="8"/>old'
        '<deleteEnd Id="1" TcId="8" paraend="1"/>'
        '<insertBegin Id="2" TcId="8"/><insertEnd Id="2" TcId="8"/>',
        '<deleteBegin Id="1" TcId="8"/>old'
        '<deleteEnd Id="1" TcId="8" paraend="0"/>'
        '<deleteEnd Id="1" TcId="8" paraend="1"/>',
        '<deleteBegin Id="1" TcId="8"/>old<insertBegin Id="2" TcId="8"/>'
        '<deleteEnd Id="1" TcId="8" paraend="1"/>',
    ],
)
def test_invalid_boundary_falls_back_and_never_joins_following_paragraph(bad):
    content = f"<p><run><t>before{bad}</t></run></p><p><run><t>after</t></run></p>"
    doc = load(content)
    assert doc.report.status == "partial"
    assert doc.to_text().endswith("\nafter")
    assert all(run.revision is None for run in doc.sections[0].blocks[0].runs)
    with pytest.raises(UnknownRecordError):
        load(content, strict=True)


def test_paragraph_end_metadata_is_published_only_after_successful_validation():
    import xml.etree.ElementTree as ET

    element = ET.fromstring(
        '<t><deleteBegin Id="1" TcId="8"/>old'
        '<deleteEnd Id="1" TcId="8" paraend="1"/>tail</t>'
    )
    boundaries = []
    with pytest.raises(NotSupportedError, match="follows"):
        split_revision_scope([element], paragraph_end_ranges=boundaries)
    assert boundaries == []


def test_nested_revision_on_paragraph_mark_applies_to_both_views():
    doc = load(
        '<p><run><t>base<insertBegin Id="1" TcId="8"/>'
        '<deleteBegin Id="2" TcId="9"/>old'
        '<deleteEnd Id="2" TcId="9" paraend="1"/>'
        '<insertEnd Id="1" TcId="8" paraend="1"/></t></run></p>'
        "<p><run><t>last</t></run></p>",
        strict=True,
    )
    assert doc.to_text() == "baselast"
    assert doc.to_text(revision_view="original") == "baselast"
    assert doc.to_text(revision_view="all") == "baseold\nlast"
    ranges = doc.sections[0].blocks[0].runs[-1].revision["ranges"]
    assert [r["kind"] for r in ranges] == ["insert", "delete"]


def test_joined_projection_preserves_font_and_hyperlink(
    tmp_path,
):
    path = tmp_path / "format.hwpx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "Contents/header.xml",
            '<head><charPr id="1" bold="1"/><charPr id="2" italic="1"/></head>',
        )
        archive.writestr(
            "Contents/section0.xml",
            '<sec><p><run charPrIDRef="1"><t>first'
            '<deleteBegin Id="1" TcId="8"/>'
            '<deleteEnd Id="1" TcId="8" paraend="1"/></t></run></p>'
            '<p><run charPrIDRef="2"><ctrl>'
            '<fieldBegin id="x" type="HYPERLINK"><parameters>'
            '<stringParam name="Path">https://example.com</stringParam>'
            "</parameters></fieldBegin></ctrl><t>last</t>"
            '<ctrl><fieldEnd beginIDRef="x"/></ctrl></run></p></sec>',
        )
    doc = openhanji.open(path, strict=True)
    assert doc.to_text() == "firstlast"
    assert doc.to_markdown() == "**first**[_last_](https://example.com)"
    assert doc.sections[0].blocks[0].runs[0].bold
    assert doc.sections[0].blocks[1].runs[1].italic
    assert doc.sections[0].blocks[1].runs[1].href == "https://example.com"


def test_cli_paragraph_break_views_and_json_source(tmp_path):
    path = tmp_path / "boundary.hwpx"
    content = (
        '<p><run><t>first<deleteBegin Id="1" TcId="8"/>old'
        '<deleteEnd Id="1" TcId="8" paraend="1"/></t></run></p>'
        "<p><run><t>last</t></run></p>"
    )
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("Contents/section0.xml", f"<sec>{content}</sec>")
    runner = CliRunner()
    for fmt in ["text", "markdown"]:
        sep = "\n" if fmt == "text" else "\n\n"
        for view in ["final", "original", "all"]:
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
            assert result.output.strip() == (
                "firstlast" if view == "final" else "firstold" + sep + "last"
            )
    result = runner.invoke(
        main,
        ["extract", "--stdout", str(path), "--format", "json", "--schema-version", "2"],
    )
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    jsonschema.validate(data, SCHEMA)
    assert [node["text"] for node in data["nodes"]] == ["firstold", "last"]


def test_parser_reuse_clears_paragraph_end_plans(tmp_path):
    path = tmp_path / "reused.hwpx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("Contents/section0.xml", "<sec>" + paragraph("old") + "</sec>")
    parser = HwpxParser(strict=True)
    source = parser.parse(path).to_json(schema_version=2)
    assert parser._paragraph_end_runs == {}
    assert parser.parse(path).to_json(schema_version=2) == source
    assert parser._paragraph_end_runs == {}


def test_cancellation_after_boundary_planning_discards_temporary_state(
    tmp_path, monkeypatch
):
    import openhanji.parsers.hwpx as hwpx
    from openhanji.exceptions import ExtractionCancelledError
    from tests.unit.test_hwpx_cancellation import capture_archives

    path = tmp_path / "cancel.hwpx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "Contents/section0.xml",
            "<sec>"
            + paragraph("first")
            + '<p><run><t><deleteBegin Id="2" TcId="8"/>start</t>'
            + "<t>middle</t>" * 300
            + '<t>end<deleteEnd Id="2" TcId="8" paraend="1"/></t></run></p></sec>',
        )
    archives = capture_archives(monkeypatch)
    calls = 0
    work = 0
    original = hwpx.split_revision_scope
    parser = HwpxParser(cancelled=lambda: work >= 128)

    def instrument(elements, *, checkpoint, **options):
        nonlocal calls
        calls += 1
        if calls == 1:
            return original(elements, checkpoint=checkpoint, **options)
        assert parser._paragraph_end_runs

        def count_work():
            nonlocal work
            work += 1
            checkpoint()

        return original(elements, checkpoint=count_work, **options)

    monkeypatch.setattr(hwpx, "split_revision_scope", instrument)
    with pytest.raises(ExtractionCancelledError):
        parser.parse(path)
    assert archives and all(a.fp is None for a in archives)
    assert parser._paragraph_end_runs == {}
    assert parser._revision_chunks == {}


def test_long_chain_preserves_all_text_and_source_paragraphs():
    count = 1500
    content = (
        "".join(
            '<p><run><t>x<deleteBegin Id="1" TcId="8"/>'
            '<deleteEnd Id="1" TcId="8" paraend="1"/></t></run></p>'
            for _ in range(count)
        )
        + "<p><run><t>last</t></run></p>"
    )
    doc = load(content, strict=True)
    assert doc.to_text() == "x" * count + "last"
    assert len(doc.sections[0].blocks) == count + 1
    assert doc.to_text(revision_view="original") == "x\n" * count + "last"


@pytest.mark.parametrize("deleted_text", ["old", ""])
def test_next_merged_paragraph_confirms_deleted_break_without_paraend_flag(
    deleted_text,
):
    doc = load(
        f'<p><run><t>before<deleteBegin Id="1" TcId="2"/>{deleted_text}'
        '<deleteEnd Id="1" TcId="2" paraend="0"/></t></run></p>'
        '<p merged="1"><run><t>after</t></run></p>',
        strict=True,
    )
    before = doc.to_json(schema_version=2)
    assert doc.to_text() == "beforeafter"
    assert doc.to_text(revision_view="original") == f"before{deleted_text}\nafter"
    assert doc.to_text(revision_view="all") == f"before{deleted_text}\nafter"
    boundary = doc.sections[0].blocks[0].runs[-1]
    assert boundary.semantic["next_merged"] is True
    assert boundary.revision is None
    assert doc.to_json(schema_version=2) == before


def test_next_merged_flag_does_not_cross_cell_owners():
    doc = load(
        '<p><run><tbl rowCnt="1" colCnt="2"><tr>'
        '<tc><subList><p><run><t>before<deleteBegin Id="1" TcId="2"/>old'
        '<deleteEnd Id="1" TcId="2" paraend="0"/></t></run></p></subList></tc>'
        '<tc><subList><p merged="1"><run><t>after</t></run></p></subList></tc>'
        "</tr></tbl></run></p>",
        strict=True,
    )
    assert doc.to_text() == "before\tafter"
    assert not any(
        (r.semantic or {}).get("next_merged")
        for v in doc.walk()
        for r in getattr(v.node, "runs", [])
    )


def test_next_merged_flag_does_not_enable_partial_malformed_revision_filtering():
    doc = load(
        '<p><run><t>before<deleteBegin Id="1" TcId="2"/>old'
        '<deleteEnd Id="9" TcId="2" paraend="0"/></t></run></p>'
        '<p merged="1"><run><t>after</t></run></p>'
    )
    assert doc.report.status == "partial"
    assert doc.to_text() == "beforeold\nafter"
    assert not any(
        (r.semantic or {}).get("next_merged")
        for v in doc.walk()
        for r in getattr(v.node, "runs", [])
    )
