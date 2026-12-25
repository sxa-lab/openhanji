import json

import pytest

from openhanji import Cell, Chart, Document, Drawing, Paragraph, Row, Run, Table


@pytest.mark.parametrize("view", ["final", "original", "all"])
@pytest.mark.parametrize("operation", ["text", "markdown"])
@pytest.mark.parametrize("cycle", [False, True])
def test_revision_exports_validate_original_ownership(view, operation, cycle):
    first = Paragraph(
        text="first", runs=[Run("first", revision={"ranges": [{"kind": "insert"}]})]
    )
    if cycle:
        node = Drawing(kind="rect")
        node.children.append(node)
        document = Document(body=[first, node])
    else:
        shared = Paragraph(text="shared", runs=[Run("shared")])
        document = Document(
            body=[first, shared, Table(rows=[Row(cells=[Cell(blocks=[shared])])])]
        )
    with pytest.raises(ValueError, match="multiple owners or a cycle"):
        getattr(document, "to_" + operation)(revision_view=view)


@pytest.mark.parametrize("owned", [False, True])
@pytest.mark.parametrize("operation", ["text", "markdown", "json"])
def test_unsupported_chart_keeps_stored_caption_once(owned, operation):
    chart = Chart(data={"supported": False}, caption="Stored caption")
    if owned:
        chart.caption_blocks = [Paragraph(text="Stored caption")]
    document = Document(body=[Paragraph(text="before"), chart, Paragraph(text="after")])
    before = document.to_json(schema_version=2)
    result = getattr(document, "to_" + operation)()
    if operation == "json":
        result = "\n".join(
            block.get("text", "") for block in json.loads(result)["body"]
        )
    assert result.count("Stored caption") == 1
    assert (
        result.index("before") < result.index("Stored caption") < result.index("after")
    )
    assert document.to_json(schema_version=2) == before


def test_unsupported_chart_caption_preserves_nested_table_content():
    table = Table(rows=[Row(cells=[Cell(blocks=[Paragraph(text="caption cell")])])])
    chart = Chart(data={"supported": False}, caption_blocks=[table])
    document = Document(body=[chart])
    before = document.to_json(schema_version=2)
    assert "caption cell" in document.to_text()
    assert "caption cell" in document.to_markdown()
    assert document.to_json(schema_version=2) == before


def test_unsupported_chart_caption_in_note_preserves_display_and_source():
    chart = Chart(data={"supported": False}, caption="Stored caption")
    note = Run("", children=[chart], semantic={"type": "footnote"})
    document = Document(body=[Paragraph(runs=[note])])
    before = document.to_json(schema_version=2)
    assert document.to_text() == "[footnote: Stored caption]"
    assert document.to_json(schema_version=2) == before


def test_revision_hidden_unsupported_chart_does_not_export_its_caption():
    chart = Chart(
        data={"supported": False}, caption="Stored caption", source_ref="/chart"
    )
    from openhanji import Section

    document = Document(
        sections=[
            Section(
                blocks=[chart],
                annotations=[
                    {
                        "element_type": "object_range",
                        "source_ref": "/chart",
                        "ranges": [{"kind": "delete"}],
                    }
                ],
            )
        ]
    )
    assert document.to_text(revision_view="final") == ""
    assert document.to_text(revision_view="original") == "Stored caption"
