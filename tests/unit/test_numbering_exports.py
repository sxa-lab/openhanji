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


def test_unverified_revision_numbering_remains_unresolved():
    doc = document(revision=True)
    assert doc.to_markdown(numbering="source") == "stored"


def character_numbering_document(native=False):
    doc = document()
    run = doc.paragraphs[0].runs[0]
    run.italic = True
    run.revision = {
        "ranges": [],
        "formatting": {
            "kind": "character",
            "source": "header",
            "change_ref": "change",
            "original_character_shape_id": "0",
            "original": {"italic": False},
        },
    }
    doc.sections[0].annotations.extend([
        {
            "type": "revision_metadata",
            "element_type": "trackChange",
            "source": "header",
            "source_ref": "change",
            "attributes": {"type": "CharShape"},
            "formatting_status": "resolved",
        },
        {
            "type": "revision",
            "element_type": "run",
            "attributes": {"charTcId": "1"},
            "change_status": "resolved",
            "change_source": "header",
            "change_ref": "change",
        },
    ])
    if native:
        doc.sections[0].annotations[-2:] = [
            {
                "type": "native_record", "record_tag": 96,
                "source": "header", "source_ref": "change", "revision_id": "1",
                "revision_metadata": {"kind_raw": 18, "formatting_status": "resolved"},
            },
            {
                "type": "revision", "element_type": "native_range_record",
                "ranges": [{"kind_raw": 18, "change_id": "1"}],
            },
        ]
    return doc


@pytest.mark.parametrize("view", ["final", "original", "all"])
@pytest.mark.parametrize("native", [False, True])
def test_character_history_preserves_source_labels_in_each_view(view, native):
    doc = character_numbering_document(native)
    before = doc.to_json(schema_version=2)
    assert doc.to_text(numbering="source", revision_view=view) == "7. stored"
    assert doc.to_markdown(numbering="source", revision_view=view) == (
        "7. stored" if view == "original" else "7. _stored_"
    )
    assert doc.to_json(schema_version=2) == before


@pytest.mark.parametrize(
    "variant",
    ["unresolved", "missing_snapshot", "missing_definition", "unmatched_change",
     "paragraph_change", "run_paragraph_change", "text_range"],
)
def test_incomplete_or_structural_history_does_not_reuse_source_labels(variant):
    doc = character_numbering_document()
    annotations = doc.sections[0].annotations
    if variant == "unresolved":
        annotations[-1]["change_status"] = "missing_change"
    elif variant == "missing_snapshot":
        doc.paragraphs[0].runs[0].revision = None
    elif variant == "missing_definition":
        del annotations[-2]
    elif variant == "unmatched_change":
        annotations.append({**annotations[-1], "change_ref": "unmatched"})
    elif variant == "paragraph_change":
        annotations[-2]["attributes"]["type"] = "ParaShape"
    elif variant == "run_paragraph_change":
        annotations[-1]["attributes"]["paraTcId"] = "2"
    else:
        doc.paragraphs[0].runs[0].revision["ranges"] = [
            {"kind": "insert", "change_id": "2"}
        ]
    assert doc.to_text(numbering="source") == "stored"


@pytest.mark.parametrize(
    "variant", ["structural", "unresolved", "missing", "duplicate"]
)
def test_native_character_history_requires_unambiguous_matching_definitions(variant):
    doc = character_numbering_document(native=True)
    definitions, marker = doc.sections[0].annotations[-2:]
    if variant == "structural":
        marker["ranges"][0]["kind_raw"] = 19
    elif variant == "unresolved":
        definitions["revision_metadata"]["formatting_status"] = "missing_definition"
    elif variant == "missing":
        marker["ranges"][0]["change_id"] = "2"
    else:
        doc.sections[0].annotations.append(dict(definitions))
    assert doc.to_text(numbering="source") == "stored"


@pytest.mark.parametrize(
    "variant",
    ["whole_item", "mixed_text", "missing_terminator", "different_definition"],
)
def test_decimal_list_views_count_only_verified_surviving_items(variant):
    span = {"kind": "delete", "change_id": "1"}
    paragraphs = [
        Paragraph(
            text=text,
            source_ref=f"p{index}",
            style=ParagraphStyle.LIST_ORDERED,
            runs=[Run(text)],
        )
        for index, text in enumerate(
            ["Read documents.", "Inspect tables.", "Export text."]
        )
    ]
    paragraphs[1].runs = [
        Run("Inspect tables.", revision={"ranges": [span]}),
        Run(
            "",
            semantic={"type": "paragraph_end", "next_source_ref": "p2"},
            revision={"ranges": [span]},
        ),
    ]
    annotations = [
        {
            "type": "numbering",
            "source": "section",
            "source_ref": f"p{index}",
            "status": "revision_context",
            "kind": "NUMBER",
            "level": "0",
            "definition_id": "1",
            "revision_counter_start": 1,
        }
        for index in range(3)
    ]
    annotations.append(
        {
            "type": "revision",
            "element_type": "native_range_record",
            "ranges": [{"kind_raw": 17, "change_id": "1"}],
        }
    )
    if variant == "mixed_text":
        paragraphs[1].runs.insert(0, Run("Retained text. "))
        paragraphs[1].text = "Retained text. Inspect tables."
    elif variant == "missing_terminator":
        paragraphs[1].runs.pop()
    elif variant == "different_definition":
        annotations[2]["definition_id"] = "2"
    doc = Document(
        sections=[
            Section(source_path="section", blocks=paragraphs, annotations=annotations)
        ]
    )
    before = doc.to_json(schema_version=2)
    if variant == "whole_item":
        assert doc.to_text(numbering="source") == "1. Read documents.\n2. Export text."
        assert doc.to_text(numbering="source", revision_view="original") == (
            "1. Read documents.\n2. Inspect tables.\n3. Export text."
        )
        assert doc.to_markdown(numbering="source") == (
            "1. Read documents.\n\n2. Export text."
        )
    else:
        assert doc.to_text(numbering="source") == doc.to_text()
    assert doc.to_json(schema_version=2) == before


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


def test_decimal_level_paths_follow_ancestor_counters_and_restarts():
    from openhanji.parsers.numbering import NumberingCounters, NumberingLevel

    state = NumberingCounters()
    heads = {
        0: NumberingLevel("^n", "DIGIT", 2),
        1: NumberingLevel("(^N)", "DIGIT", 3),
        2: NumberingLevel("^n", "DIGIT", 4),
    }
    labels = []
    for level in (0, 2, 2, 0, 1):
        item = {}
        assert state.advance(item, heads, level, "list", False) == "resolved"
        labels.append(item["label"])
    assert labels == ["2", "2.3.4", "2.3.5", "3", "(3.3.)"]


def test_level_paths_ignore_ancestor_display_formats_and_enforce_text_limits():
    from openhanji.exceptions import NotSupportedError
    from openhanji.parsers.numbering import NumberingCounters, NumberingLevel

    heads = {
        0: NumberingLevel("^1.", "ROMAN_CAPITAL", 1),
        1: NumberingLevel("^n", "DIGIT", 1),
    }
    item = {}
    assert NumberingCounters().advance(item, heads, 1, "list", False) == "resolved"
    assert item["label"] == "1.1"
    heads[0] = NumberingLevel("", "DIGIT", 1)
    assert NumberingCounters().advance(item, heads, 1, "list", False) == "resolved"
    assert item["label"] == "1.1"
    heads[0] = NumberingLevel("^1.", "UNKNOWN", 1)
    assert (
        NumberingCounters().advance({}, heads, 1, "list", False)
        == "unsupported_format"
    )
    heads[0] = NumberingLevel("^1.", "DIGIT", 1)
    with pytest.raises(NotSupportedError, match="label text unit limit"):
        NumberingCounters(max_text_units=2).advance({}, heads, 1, "list", False)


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
        ("DIGIT", 3, "^n", ["3", "4", "5"]),
        ("DIGIT", 3, "(^N)", ["(3.)", "(4.)", "(5.)"]),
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
                '<head><numbering id="1" start="0">'
                f'<paraHead level="1" start="{start}" numFormat="{kind}">'
                f'{pattern}</paraHead></numbering><paraPr id="1">'
                '<heading type="NUMBER" idRef="1" level="0"/></paraPr></head>',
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


@pytest.mark.parametrize("format_name", ["hwp", "hwpx"])
@pytest.mark.parametrize("other_counter", [False, True])
def test_added_numbering_original_view_restores_plain_paragraph(
    tmp_path, format_name, other_counter
):
    import json
    import struct
    import zipfile

    import jsonschema

    import openhanji
    from tests.helpers.hwp_fixtures import make_hwp, paragraph, raw_deflate, record
    from tests.unit.test_hwp_docinfo import numbering
    from tests.unit.test_rich_document import SCHEMA

    if format_name == "hwp":
        current = bytearray(54)
        struct.pack_into("<I", current, 0, 2 << 23)
        struct.pack_into("<H", current, 30, 1)
        source = bytearray(paragraph("Read\r", shape=1))
        struct.pack_into("<H", source, 4 + 14, 1)
        source += record(70, struct.pack("<III", 0, 4, 19 << 24 | 1), 1)
        source += paragraph("More\r", shape=int(other_counter))
        definitions = record(23, numbering()) + record(25, bytes(54))
        definitions += record(25, bytes(current))
        definitions += record(
            96, struct.pack("<I5HHHIII", 19, 2026, 12, 15, 4, 21, 1, 0, 4, 0, 0)
        )
        definitions += record(
            97, struct.pack("<I", 9) + "OpenHanji".encode("utf-16le") + bytes(8)
        )
        path = make_hwp(
            tmp_path / "numbering-history.hwp",
            docinfo=definitions,
            body={0: paragraph("Read\r", shape=1)},
            flags=1 << 14,
            assets={"ViewText/Section0": raw_deflate(bytes(source))},
        )
    else:
        path = tmp_path / "numbering-history.hwpx"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr(
                "Contents/header.xml",
                '<head><numbering id="1" start="1"><paraHead level="1" start="1" '
                'numFormat="DIGIT">^1.</paraHead></numbering>'
                '<paraPr id="0"><align horizontal="JUSTIFY"/></paraPr>'
                '<paraPr id="1"><align horizontal="JUSTIFY"/>'
                '<heading type="NUMBER" idRef="1" level="0"/></paraPr>'
                '<trackChanges><trackChange id="1" type="ParaShape" '
                'parashapeID="0" authorID="1"/></trackChanges><trackChangeAuthors>'
                '<trackChangeAuthor id="1" name="OpenHanji"/>'
                '</trackChangeAuthors></head>',
            )
            archive.writestr(
                "Contents/section0.xml",
                '<sec><p paraPrIDRef="1" paraTcId="1"><run><t>Read</t></run></p>'
                f'<p paraPrIDRef="{int(other_counter)}">'
                '<run><t>More</t></run></p></sec>',
            )
    doc = openhanji.open(path)
    before = doc.to_json(schema_version=2)
    assert doc.to_markdown().splitlines()[0] == "1. Read"
    assert doc.to_markdown(revision_view="original").splitlines()[0] == "Read"
    original = doc._revision_projection("original").paragraphs[0]
    assert original.style == ParagraphStyle.BODY and original.level == 0
    assert original.formatting["paragraph_shape_id"] == "0"
    expected = "Read" if other_counter else "1. Read"
    for export in [doc.to_text, doc.to_markdown]:
        assert export(numbering="source").splitlines()[0] == expected
        assert (
            export(numbering="source", revision_view="original").splitlines()[0]
            == "Read"
        )
    assert doc.to_json(schema_version=2) == before
    jsonschema.validate(json.loads(before), SCHEMA)
