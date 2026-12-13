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
            main,
            [
                "extract",
                "--stdout",
                str(path),
                "--format",
                fmt,
                "--numbering",
                "source",
            ],
        )
        assert result.exit_code == 0, result.output
        assert result.output.strip() == getattr(doc, "to_" + fmt)(numbering="source")
        assert result.output.strip() == "7. stored"
    result = CliRunner().invoke(
        main,
        ["extract", "--stdout", str(path), "--format", "json", "--numbering", "source"],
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


@pytest.mark.parametrize(
    "format_name,start,label",
    [
        ("LATIN_CAPITAL", 28, "B"),
        ("LATIN_SMALL", 27, "a"),
        ("CIRCLED_DIGIT", 21, "①"),
        ("CIRCLED_LATIN_CAPITAL", 27, "Ⓐ"),
        ("CIRCLED_LATIN_SMALL", 28, "ⓑ"),
        ("HANGUL_SYLLABLE", 28, "허"),
        ("HANGUL_SYLLABLE", 84, "히"),
        ("HANGUL_JAMO", 15, "ㄱ"),
        ("CIRCLED_HANGUL_SYLLABLE", 15, "㉮"),
        ("CIRCLED_HANGUL_JAMO", 15, "㉠"),
        ("CIRCLED_IDEOGRAPH", 11, "㊀"),
        ("DECAGON_CIRCLE", 13, "병"),
        ("DECAGON_CIRCLE_HANJA", 13, "丙"),
        ("ROMAN_CAPITAL", 19, "XIX"),
        ("ROMAN_SMALL", 19, "xix"),
        ("HANGUL_PHONETIC", 25, "이십오"),
        ("IDEOGRAPH", 25, "二十五"),
    ],
)
def test_documented_number_formats_produce_source_export_labels(
    tmp_path, format_name, start, label
):
    import zipfile

    import openhanji

    path = tmp_path / "number-format.hwpx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "Contents/header.xml",
            f'<head><numbering id="1" start="{start}"><paraHead level="1" '
            f'start="{start}" numFormat="{format_name}">^1.</paraHead></numbering>'
            '<paraPr id="1"><heading type="NUMBER" idRef="1" level="0"/>'
            "</paraPr></head>",
        )
        archive.writestr(
            "Contents/section0.xml",
            '<sec><p paraPrIDRef="1"><run><t>stored</t></run></p></sec>',
        )
    doc = openhanji.open(path)
    assert doc.to_text(numbering="source") == label + ". stored"
    assert doc.to_markdown(numbering="source") == label + ". stored"
    assert doc.paragraphs[0].text == "stored"


def test_unknown_number_notation_stays_unresolved_at_large_counters():
    format_name, start = "UNOBSERVED", 2**32 - 1
    from openhanji.parsers.numbering import NumberingCounters, NumberingLevel

    counters = NumberingCounters(max_text_units=8)
    annotation = {}
    status = counters.advance(
        annotation, {0: NumberingLevel("^1.", format_name, start)}, 0, "list", False
    )
    assert status == "unsupported_format"
    assert "label" not in annotation


@pytest.mark.parametrize(
    "kind,start,expected",
    [
        ("ROMAN_CAPITAL", 999, "CMXCIX"),
        ("ROMAN_CAPITAL", 1000, "I"),
        ("ROMAN_SMALL", 1998, "cmxcix"),
        ("ROMAN_SMALL", 1999, "i"),
        ("HANGUL_PHONETIC", 99, "구십구"),
        ("HANGUL_PHONETIC", 100, "일"),
        ("HANGUL_PHONETIC", 199, "일"),
        ("IDEOGRAPH", 99, "九十九"),
        ("IDEOGRAPH", 100, "一"),
        ("IDEOGRAPH", 199, "一"),
    ],
)
def test_documented_rollover_preserves_counter_and_changes_only_display(
    kind, start, expected
):
    from openhanji.parsers.numbering import NumberingCounters, NumberingLevel

    state = NumberingCounters()
    annotation = {}
    assert (
        state.advance(
            annotation, {0: NumberingLevel("^1.", kind, start)}, 0, "list", False
        )
        == "resolved"
    )
    assert annotation["counter"] == start and annotation["label"] == expected + "."
    assert state.counters["list"][0] == start


def test_numbering_caret_consumes_one_code_and_keeps_the_following_digit_literal():
    from openhanji.parsers.numbering import NumberingCounters, NumberingLevel

    state = NumberingCounters()
    heads = {i: NumberingLevel("^1.", "DIGIT", 1) for i in range(10)}
    heads[0] = NumberingLevel("^1.", "ROMAN_CAPITAL", 1)
    heads[8] = NumberingLevel("^n)", "HANGUL_JAMO", 1)
    heads[9] = NumberingLevel("^9.^10)", "ROMAN_SMALL", 1)
    annotation = {}
    assert state.advance(annotation, heads, 9, "list", True) == "resolved"
    assert annotation["label"] == "ㄱ.I0)"
    heads[9] = NumberingLevel("^:.", "ROMAN_SMALL", 1)
    assert state.advance(annotation, heads, 9, "list", True) == "resolved"
    assert annotation["label"] == "ii."


def test_literal_numbering_template_repeats_without_mutating_its_source():
    from openhanji.parsers.numbering import NumberingCounters, NumberingLevel

    state = NumberingCounters()
    head = NumberingLevel("1.", "DIGIT", 7)
    for number in [7, 8]:
        annotation = {}
        assert state.advance(annotation, {0: head}, 0, "list", False) == "resolved"
        assert annotation["label"] == "1." and annotation["counter"] == number
    assert head.pattern == "1." and head.start == 7


@pytest.mark.parametrize("suffix", ["hwp", "hwpx"])
@pytest.mark.parametrize(
    "kind,start,pattern,labels",
    [
        ("ROMAN_CAPITAL", 999, "^1.", ["CMXCIX.", "I.", "II."]),
        ("HANGUL_PHONETIC", 99, "^1.", ["구십구.", "일.", "이."]),
        ("IDEOGRAPH", 99, "^1.", ["九十九.", "一.", "二."]),
        ("ROMAN_CAPITAL", 1, "^10)", ["I0)", "II0)", "III0)"]),
        ("DIGIT", 3, "1.", ["1.", "1.", "1."]),
    ],
)
def test_number_shape_rules_survive_both_parsers_schema_and_exports(
    tmp_path, suffix, kind, start, pattern, labels
):
    import json
    import struct
    import zipfile
    from importlib.resources import files

    import jsonschema

    import openhanji
    from openhanji.parsers.numbering import NUMBER_FORMATS
    from tests.helpers.hwp_fixtures import make_hwp, paragraph, record, string

    path = tmp_path / ("numbering." + suffix)
    if suffix == "hwp":
        heads = b"".join(
            struct.pack(
                "<IhhI",
                (NUMBER_FORMATS.index(kind) << 5) if i == 0 else 0,
                0,
                0,
                0xFFFFFFFF,
            )
            + string(pattern if i == 0 else f"^{i + 1}.")
            for i in range(7)
        )
        definition = heads + struct.pack("<H7I", 1, start, 1, 1, 1, 1, 1, 1)
        shape = (
            struct.pack("<I", 2 << 23) + bytes(26) + struct.pack("<H", 1) + bytes(22)
        )
        make_hwp(
            path,
            docinfo=record(23, definition) + record(25, shape),
            body={0: paragraph("one\r") + paragraph("two\r") + paragraph("three\r")},
        )
    else:
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr(
                "Contents/header.xml",
                f'<head><numbering id="1" start="0"><paraHead level="1" start="{start}" numFormat="{kind}">{pattern}</paraHead></numbering><paraPr id="1"><heading type="NUMBER" idRef="1" level="0"/></paraPr></head>',
            )
            archive.writestr(
                "Contents/section0.xml",
                "<sec>"
                + "".join(
                    f'<p paraPrIDRef="1"><run><t>{text}</t></run></p>'
                    for text in ["one", "two", "three"]
                )
                + "</sec>",
            )
    doc = openhanji.open(path)
    before = doc.to_json(schema_version=2)
    annotations = [
        a
        for section in doc.sections
        for a in section.annotations
        if a.get("type") == "numbering"
    ]
    assert [a["label"] for a in annotations] == labels
    assert [a["counter"] for a in annotations] == [start, start + 1, start + 2]
    assert doc.to_text() == "one\ntwo\nthree"
    expected = "\n".join(
        label + " " + text for label, text in zip(labels, ["one", "two", "three"])
    )
    assert doc.to_text(numbering="source") == expected
    assert all(
        line in doc.to_markdown(numbering="source") for line in expected.splitlines()
    )
    schema = json.loads(
        files("openhanji").joinpath("schemas/document-v2.schema.json").read_text()
    )
    jsonschema.validate(json.loads(before), schema)
    assert doc.to_json(schema_version=2) == before


@pytest.mark.parametrize(
    "value,expected", [(1, "*"), (4, "§"), (5, "**"), (18, "†††††")]
)
def test_inline_symbol_number_sequence(value, expected):
    from openhanji.parsers.numbering import format_auto_number

    assert format_auto_number(value, "SYMBOL") == expected
