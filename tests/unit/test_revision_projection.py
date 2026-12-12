"""Revision views preserve source content and recursive ownership."""

import json
from importlib.resources import files

import jsonschema
import pytest

from openhanji.document import (
    Cell,
    Document,
    ImageRef,
    Paragraph,
    Row,
    Run,
    Section,
    Table,
)


def paragraph():
    runs = [
        Run("base"),
        Run(
            "old",
            revision={"ranges": [{"kind": "delete", "id": "1", "change_id": "2"}]},
        ),
        Run(
            "new",
            revision={"ranges": [{"kind": "insert", "id": "3", "change_id": "4"}]},
        ),
    ]
    return Paragraph(text="baseoldnew", runs=runs)


@pytest.mark.parametrize(
    ("view", "expected"),
    [("final", "basenew"), ("original", "baseold"), ("all", "baseoldnew")],
)
def test_projection_in_all_regions(view, expected):
    note = Run(
        "[footnote: baseoldnew]", semantic={"type": "footnote"}, children=[paragraph()]
    )
    table = Table(
        rows=[Row(cells=[Cell(blocks=[paragraph()])])],
        caption="baseoldnew",
        caption_blocks=[paragraph()],
    )
    image = ImageRef(caption="baseoldnew", caption_blocks=[paragraph()])
    doc = Document(
        sections=[
            Section(
                headers=[paragraph()],
                blocks=[
                    paragraph(),
                    table,
                    image,
                    Paragraph(text=note.text, runs=[note]),
                ],
                footers=[paragraph()],
            )
        ]
    )
    text = doc.to_text(revision_view=view)
    assert text.count(expected) == 7
    markdown = doc.to_markdown(revision_view=view)
    assert expected in markdown
    assert doc.sections[0].blocks[0].text == "baseoldnew"
    assert doc.to_text(revision_view="all").count("baseoldnew") == 7


def test_nested_mixed_revision_excluded_from_both_views():
    run = Run(
        "nested",
        revision={
            "ranges": [
                {"kind": "insert", "id": "1", "change_id": "1"},
                {"kind": "delete", "id": "2", "change_id": "2"},
            ]
        },
    )
    doc = Document(body=[Paragraph(text="nested", runs=[run])])
    assert doc.to_text() == ""
    assert doc.to_markdown(revision_view="original") == ""
    assert doc.to_text(revision_view="all") == "nested"


def test_json_keeps_revisions_and_validates():
    doc = Document(body=[paragraph()])
    data = json.loads(doc.to_json(schema_version=2))
    schema = json.loads(
        files("openhanji").joinpath("schemas/document-v2.schema.json").read_text()
    )
    jsonschema.validate(data, schema)
    assert data["nodes"][0]["runs"][1]["revision"]["ranges"][0]["kind"] == "delete"
    assert data["nodes"][0]["text"] == "baseoldnew"


@pytest.mark.parametrize("method", ["to_text", "to_markdown"])
def test_invalid_view_rejected_on_empty_document(method):
    with pytest.raises(ValueError, match="revision_view"):
        getattr(Document(), method)(revision_view="guess")


def test_cli_revision_view(tmp_path):
    import zipfile

    from click.testing import CliRunner

    from openhanji.cli import main

    path = tmp_path / "revised.hwpx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "Contents/section0.xml",
            '<sec><p><run><t>base<insertBegin Id="1" TcId="2"/>new'
            '<insertEnd Id="1" TcId="2"/></t></run></p></sec>',
        )
    runner = CliRunner()
    result = runner.invoke(
        main,
        [
            "extract",
            "--stdout",
            str(path),
            "--format",
            "text",
            "--revision-view",
            "original",
        ],
    )
    assert result.exit_code == 0, result.output
    assert result.output.strip() == "base"
    result = runner.invoke(main, ["extract", "--stdout", str(path), "--format", "text"])
    assert result.exit_code == 0, result.output
    assert result.output.strip() == "basenew"


def test_readable_revision_chunks_share_identical_markdown_decoration():
    runs = [
        Run("prefix", bold=True),
        Run(
            "old",
            bold=True,
            revision={"ranges": [{"kind": "delete", "id": "1", "change_id": "2"}]},
        ),
        Run("suffix", bold=True),
    ]
    doc = Document(body=[Paragraph(text="prefixoldsuffix", runs=runs)])
    before = doc.to_json(schema_version=2)
    assert doc.to_markdown() == "**prefixsuffix**"
    assert doc.to_markdown(revision_view="original") == "**prefixoldsuffix**"
    assert doc.to_markdown(revision_view="all") == "**prefixoldsuffix**"
    assert doc.to_json(schema_version=2) == before
