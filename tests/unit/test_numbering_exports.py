import pytest

from openhanji import Document, Paragraph, ParagraphStyle, Run, Section


def document(status="resolved", revision=False):
    p = Paragraph(
        text="stored",
        source_ref="p1",
        style=ParagraphStyle.LIST_ORDERED,
        runs=[
            Run(
                "stored",
                revision={"ranges": [{"kind": "insert"}]} if revision else None,
            )
        ],
    )
    return Document(
        sections=[
            Section(
                source_path="section",
                blocks=[p],
                annotations=[
                    {
                        "type": "numbering",
                        "source": "section",
                        "source_ref": "p1",
                        "label": "7.",
                        "status": status,
                    }
                ],
            )
        ]
    )


def test_source_labels_are_optional_export_projections():
    doc = document()
    original = doc.to_json(schema_version=2)
    assert doc.to_text() == "stored"
    assert doc.to_markdown() == "1. stored"
    assert doc.to_text(numbering="source") == "7. stored"
    assert doc.to_markdown(numbering="source") == "7. stored"
    assert doc.to_json(schema_version=2) == original


@pytest.mark.parametrize(
    "status", ["missing_context", "unsupported_format", "revision_context"]
)
def test_unresolved_source_labels_are_not_replaced_with_generic_counters(status):
    doc = document(status)
    assert doc.to_text(numbering="source") == "stored"
    assert doc.to_markdown(numbering="source") == "stored"


def test_revision_dependent_source_numbering_is_not_recalculated():
    doc = document(revision=True)
    assert doc.to_markdown(numbering="source") == "stored"


def test_source_label_is_emitted_once_for_split_paragraph_fragments():
    doc = document()
    doc.sections[0].blocks.append(Paragraph(text="tail", source_ref="p1"))
    assert doc.to_text(numbering="source") == "7. stored\ntail"


@pytest.mark.parametrize("method", ["to_text", "to_markdown"])
def test_numbering_mode_rejects_unknown_values(method):
    with pytest.raises(ValueError, match="numbering"):
        getattr(document(), method)(numbering="unknown")


@pytest.mark.parametrize("format_name", ["hwp", "hwpx"])
def test_empty_numbered_table_parent_has_a_source_owner_and_label(
    tmp_path, format_name
):
    import struct
    import zipfile

    import openhanji
    from tests.helpers.hwp_fixtures import anchor, make_hwp, paragraph, record, table
    from tests.unit.test_hwp_docinfo import numbering

    if format_name == "hwp":
        shape = (
            struct.pack("<I", 2 << 23) + bytes(26) + struct.pack("<H", 1) + bytes(22)
        )
        path = make_hwp(
            tmp_path / "numbered.hwp",
            docinfo=record(23, numbering()) + record(25, shape),
            body={
                0: paragraph(anchor("tbl ") + "\r".encode("utf-16le"))
                + table([(0, 0, 1, 1, paragraph("cell\r", 2))], 1, 1)
            },
        )
    else:
        path = tmp_path / "numbered.hwpx"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr(
                "Contents/header.xml",
                '<head><numbering id="1" start="1"><paraHead level="1" start="1" '
                'numFormat="DIGIT">^1.</paraHead></numbering><paraPr id="1">'
                '<heading type="NUMBER" idRef="1" level="0"/></paraPr></head>',
            )
            archive.writestr(
                "Contents/section0.xml",
                '<sec><p paraPrIDRef="1"><run><tbl><tr><tc><p><run>'
                "<t>cell</t></run></p></tc></tr></tbl></run></p></sec>",
            )
    doc = openhanji.open(path)
    source = next(
        a for a in doc.sections[0].annotations if a.get("type") == "numbering"
    )
    assert any(p.source_ref == source["source_ref"] for p in doc.paragraphs)
    assert doc.to_text(numbering="source").splitlines()[0] == "1."


def test_cli_source_numbering_matches_api_and_rejects_json(tmp_path):
    import zipfile

    from click.testing import CliRunner

    import openhanji
    from openhanji.cli import main

    path = tmp_path / "labels.hwpx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "Contents/header.xml",
            '<head><numbering id="1" start="7"><paraHead level="1" start="7" '
            'numFormat="DIGIT">^1.</paraHead></numbering><paraPr id="1">'
            '<heading type="NUMBER" idRef="1" level="0"/></paraPr></head>',
        )
        archive.writestr(
            "Contents/section0.xml",
            '<sec><p paraPrIDRef="1"><run><t>stored</t></run></p></sec>',
        )
    doc = openhanji.open(path)
    for fmt in ["text", "markdown"]:
        result = CliRunner().invoke(
            main, ["extract", str(path), "--format", fmt, "--numbering", "source"]
        )
        assert result.exit_code == 0, result.output
        assert result.output.strip() == getattr(doc, "to_" + fmt)(numbering="source")
        assert result.output.strip() == "7. stored"
    result = CliRunner().invoke(
        main, ["extract", str(path), "--format", "json", "--numbering", "source"]
    )
    assert result.exit_code == 2
    assert "only to text and Markdown" in result.output


def test_numeric_definition_references_share_source_counter_identity(tmp_path):
    import zipfile

    import openhanji

    path = tmp_path / "numeric.hwpx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "Contents/header.xml",
            '<head><numbering id="7" start="7"><paraHead level="1" start="7" '
            'numFormat="DIGIT">^1.</paraHead></numbering><paraPr id="1">'
            '<heading type="NUMBER" idRef="007" level="0"/></paraPr></head>',
        )
        archive.writestr(
            "Contents/section0.xml",
            '<sec><p paraPrIDRef="01"><run><t>stored</t></run></p></sec>',
        )
    doc = openhanji.open(path)
    assert doc.to_text(numbering="source") == "7. stored"
