import io
import zipfile

import pytest

import openhanji
from openhanji.document import ParagraphStyle
from openhanji.options import ParseOptions


def document(style="title", outline="", heading_detection=None):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr(
            "Contents/header.xml",
            '<head><charPr id="a" height="2400"><bold/></charPr>'
            f'<style id="{style}" name="Heading 1"/></head>',
        )
        archive.writestr(
            "Contents/section0.xml",
            f'<sec><p styleIDRef="{style}" {outline}><run charPrIDRef="a">'
            "<t>Large text</t></run></p></sec>",
        )
    return openhanji.open(stream.getvalue(), heading_detection=heading_detection)


def test_default_headings_require_explicit_structure():
    assert ParseOptions().heading_detection == "structural"
    assert document().paragraphs[0].style == ParagraphStyle.BODY
    assert document(style="bullet-list").paragraphs[0].style == ParagraphStyle.BODY
    assert (
        document(outline='outlineLevel="2"').paragraphs[0].style
        == ParagraphStyle.HEADING2
    )


def test_auto_is_a_warned_structural_alias():
    with pytest.warns(DeprecationWarning, match="structural"):
        doc = document(heading_detection="auto")
    assert doc.paragraphs[0].style == ParagraphStyle.BODY


def test_chart_identity_and_exports_are_separate(tmp_path):
    from tests.unit.test_hwpx_ole_charts import document as chart_document

    path, _ = chart_document(tmp_path)
    doc = openhanji.open(path, strict=True)
    assert doc.tables == []
    (chart,) = doc.charts
    assert chart.to_dict()["type"] == "chart"
    assert list(doc.iter_charts()) == [chart]
    before = doc.to_json(schema_version=2)
    assert "category\t3.5" in doc.to_text()
    assert "Chart data" in doc.to_markdown()
    assert doc.to_json(schema_version=2) == before
    assert not any(isinstance(v.node, openhanji.Table) for v in doc.walk())


def test_chart_in_note_retains_source_kind_without_generated_source_labels(tmp_path):
    from tests.unit.test_hwp_charts import CHART

    path = tmp_path / "note-chart.hwpx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "Contents/section0.xml",
            "<sec><p><run><t>before</t><ctrl><footNote><subList><p><run>"
            '<chart chartIDRef="Chart/chart.xml"/></run></p></subList></footNote>'
            "</ctrl><t>after</t></run></p></sec>",
        )
        archive.writestr("Chart/chart.xml", CHART)
    doc = openhanji.open(path, strict=True)
    before = doc.to_json(schema_version=2)
    assert len(list(doc.iter_charts())) == 1
    assert "Chart data" not in before
    assert "[footnote: Chart data" in doc.to_text()
    assert doc.to_json(schema_version=2) == before


@pytest.mark.parametrize("kind", ["insert", "delete"])
def test_chart_revision_projects_source_objects_without_table_substitution(
    tmp_path, kind
):
    import json

    import jsonschema

    from tests.unit.test_hwp_charts import CHART
    from tests.unit.test_rich_document import SCHEMA

    path = tmp_path / "revision-chart.hwpx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "Contents/section0.xml",
            f'<sec><p><run><t><{kind}Begin Id="1" TcId="2"/></t>'
            '<chart chartIDRef="Chart/chart.xml"/>'
            f'<t><{kind}End Id="1" TcId="2" paraend="0"/></t></run></p></sec>',
        )
        archive.writestr("Chart/chart.xml", CHART)
    doc = openhanji.open(path, strict=True)
    before = doc.to_json(schema_version=2)
    jsonschema.validate(json.loads(before), SCHEMA)
    hidden = "final" if kind == "delete" else "original"
    visible = "original" if kind == "delete" else "final"
    assert not doc._revision_projection(hidden).charts
    assert len(doc._revision_projection(visible).charts) == 1
    assert doc.to_text(revision_view=hidden) == ""
    assert "Chart data" in doc.to_text(revision_view=visible)
    assert doc.charts[0].data["series"][0]["name"] == ""
    assert "Series 1" not in before
    assert doc.to_json(schema_version=2) == before


def test_chart_cache_text_limit_is_enforced_during_parsing(tmp_path):
    from tests.unit.test_hwpx_ole_charts import document as chart_document

    path, _ = chart_document(tmp_path)
    with pytest.raises(
        openhanji.NotSupportedError, match="Chart cache text unit limit"
    ):
        openhanji.open(
            path, options=ParseOptions(limits=openhanji.ResourceLimits(text_units=2))
        )


def test_chart_export_checks_ownership_before_projecting_captions():
    chart = openhanji.Chart()
    chart.caption_blocks.append(chart)
    doc = openhanji.Document(body=[chart])
    with pytest.raises(ValueError, match="multiple owners or a cycle"):
        doc.to_text()
    with pytest.raises(ValueError, match="multiple owners or a cycle"):
        doc.to_json(schema_version=1)


def test_chart_in_caption_keeps_generated_rows_out_of_source_caption(tmp_path):
    from tests.unit.test_hwp_charts import CHART

    path = tmp_path / "compound-caption.hwpx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "Contents/section0.xml",
            "<sec><p><run><tbl><caption><subList><p><run><t>Source caption</t>"
            '<chart chartIDRef="Chart/chart.xml"/></run></p></subList></caption>'
            "<tr><tc><p><run><t>body</t></run></p></tc></tr></tbl>"
            "</run></p></sec>",
        )
        archive.writestr("Chart/chart.xml", CHART)
    doc = openhanji.open(path, strict=True)
    assert doc.tables[0].caption == "Source caption"
    assert len(list(doc.iter_charts())) == 1
    assert "Chart data" not in doc.to_json(schema_version=2)
    assert "Chart data" in doc.to_markdown()


def test_readable_chart_exports_keep_numeric_sparse_index_order():
    import json

    from openhanji.parsers.hwpx_charts import extract_chart
    from tests.unit.test_chart_data import cache, chart

    data = json.loads(
        json.dumps(
            extract_chart(
                chart(
                    cache("xVal", [(10, "ten"), (2, "two")])
                    + cache("yVal", [(10, "100"), (2, "20")])
                )
            )
        )
    )
    doc = openhanji.Document(body=[openhanji.Chart(data=data)])
    before = doc.to_json(schema_version=2)
    text = doc.to_text()
    assert text.index("two\t20") < text.index("ten\t100")
    assert doc.to_json(schema_version=2) == before
