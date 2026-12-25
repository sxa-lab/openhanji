"""Readable drawing projections preserve nested content exactly once."""

from openhanji import Cell, Document, Drawing, ImageRef, Paragraph, Row, Run, Table


def test_nested_drawing_in_table_exports_content_once():
    inner = Table(rows=[Row(cells=[Cell(blocks=[Paragraph("nested cell")])])])
    group = Drawing(
        children=[Paragraph("box text"), inner, ImageRef(caption="figure")],
        caption_blocks=[Paragraph("group caption")],
    )
    outer = Table(rows=[Row(cells=[Cell(blocks=[group])])])
    doc = Document(body=[outer])
    for output in (doc.to_text(), doc.to_markdown()):
        for value in ("nested cell", "box text", "figure", "group caption"):
            assert output.count(value) == 1
    assert doc.to_markdown().count("<table>") == 2


def test_owned_note_drawing_uses_recursive_markdown_projection():
    group = Drawing(
        children=[Paragraph("note body")], caption_blocks=[Paragraph("caption")]
    )
    run = Run(
        "[footnote: note body\ncaption]",
        semantic={"type": "footnote"},
        children=[group],
    )
    doc = Document(body=[Paragraph(text=run.text, runs=[run])])
    output = doc.to_markdown()
    assert output.count("note body") == 1
    assert output.count("caption") == 1
    assert '<aside data-type="footnote">' in output
