import struct

import pytest

from openhanji.parsers.hwp import tree
from openhanji.parsers.hwp_numbering import HwpNumberingState
from openhanji.parsers.hwp_records import records
from openhanji.parsers.hwp_support import DocInfo, Numbering, NumberLevel, ParaFormat
from tests.helpers.hwp_fixtures import control, paragraph, record, table


def state():
    info = DocInfo([], lambda *args: None)
    levels = (
        NumberLevel(12, 0, "^1.", 1),
        NumberLevel(268, 0, "^2.", 1),
        NumberLevel(12, 0, "^3)", 1),
    )
    info.numberings = [
        Numbering(levels, 0),
        Numbering((NumberLevel(12, 0, "^1.", 9),), 9),
    ]
    info.paras = [
        ParaFormat(None, 0, 0, 0),
        ParaFormat(None, 2, 0, 1),
        ParaFormat(None, 2, 2, 1),
        ParaFormat(None, 2, 1, 1),
        ParaFormat(None, 2, 0, 2),
        ParaFormat(None, 1, 0, 0),
    ]
    return HwpNumberingState(info, lambda: None, 1000)


def annotations(s, body, **kwargs):
    roots = tree(list(records(body, "BodyText/Section0")))
    return s.section(
        roots,
        "BodyText/Section0",
        context_complete=True,
        revision_context=False,
        reserve=lambda item: None,
        **kwargs,
    )


def test_native_definition_counters_skipped_levels_and_source_locations():
    result = annotations(
        state(), b"".join(paragraph("x", shape=i) for i in [1, 2, 3, 1, 4, 1, 4])
    )
    assert [a["label"] for a in result] == ["1.", "1)", "나.", "2.", "9.", "3.", "10."]
    assert all("tag 66" in a["source_ref"] for a in result)
    assert all(a["label_basis"] == "source" for a in result)



@pytest.mark.parametrize("ancestor_pattern,ancestor_format", [("^1.", 2), ("", 0)])
def test_native_level_paths_use_counters_independently_of_ancestor_display(
    ancestor_pattern, ancestor_format
):
    numbering = state()
    numbering.info.numberings[0] = Numbering(
        (
            NumberLevel(12 | ancestor_format << 5, 0, ancestor_pattern, 1),
            NumberLevel(12 | 8 << 5, 0, "^n", 1),
            NumberLevel(12, 0, "^N", 1),
        ),
        1,
    )
    result = annotations(
        numbering, b"".join(paragraph("item", shape=i) for i in [1, 3, 2, 1, 3])
    )
    assert all(item["status"] == "resolved" for item in result)
    assert [item["label"] for item in result] == [
        "I." if ancestor_pattern else "",
        "1.1",
        "1.1.1.",
        "II." if ancestor_pattern else "",
        "2.1",
    ]


def test_native_outline_restart_and_continuation():
    s = state()

    def section(ref):
        return paragraph("outline", shape=5) + record(
            71, control("secd") + bytes(14) + struct.pack("<H", ref), 1
        )

    assert annotations(s, section(1))[0]["label"] == "1."
    assert annotations(s, section(1))[0]["label"] == "2."
    assert annotations(s, section(2))[0]["label"] == "9."


def test_native_empty_parent_counts_before_table_cells():
    result = annotations(
        state(),
        paragraph("", shape=1)
        + table([(0, 0, 1, 1, paragraph("cell", level=2, shape=1))], 1, 1),
    )
    assert [a["label"] for a in result] == ["1.", "2."]


@pytest.mark.parametrize("kind", ["head", "gso ", "fn  ", "en  "])
def test_native_unverified_owner_poisoning_is_definition_local(kind):
    body = (
        paragraph("body")
        + record(71, control(kind), 1)
        + paragraph("owned", level=2, shape=1)
        + paragraph("after", shape=1)
        + paragraph("other", shape=4)
    )
    result = annotations(state(), body)
    assert [a["status"] for a in result] == [
        "unsupported_owner",
        "missing_context",
        "resolved",
    ]
    assert result[-1]["label"] == "9."


@pytest.mark.parametrize("kind", ["fn  ", "en  "])
def test_native_note_list_uses_its_exclusive_definition(kind):
    result = annotations(
        state(),
        paragraph("body")
        + record(71, control(kind), 1)
        + paragraph("Check the extraction report.", level=2, shape=1)
        + paragraph("Retain the original document.", level=2, shape=1)
        + paragraph("Independent body list.", shape=4),
    )
    assert [a["label"] for a in result] == ["1.", "2.", "9."]
    assert all(a["status"] == "resolved" for a in result)


@pytest.mark.parametrize(
    "shape,tag,size",
    [("$rec", 79, 33), ("$ell", 80, 60), ("$arc", 81, 25), ("$pol", 82, 8)],
)
@pytest.mark.parametrize("mode", ["exclusive", "shared", "invalid"])
def test_drawing_numbering_requires_an_exclusive_definition_and_valid_list(
    shape, tag, size, mode
):
    from tests.helpers.hwp_fixtures import drawing, shape_component

    content = (
        record(72, struct.pack("<iI", 3 if mode == "invalid" else 2, 0), 3)
        + paragraph("First drawing item.\r", 3, shape=1)
        + paragraph("Second drawing item.\r", 3, shape=1)
        + record(tag, bytes(size), 3)
    )
    source = paragraph("Body item.\r", shape=1 if mode == "shared" else 0)
    source += drawing(shape_component(shape, content, root=True))
    source += paragraph("Independent list.\r", shape=4)
    result = annotations(state(), source)
    assert result[-1]["label"] == "9."
    if mode == "exclusive":
        assert [item["label"] for item in result] == ["1.", "2.", "9."]
    else:
        assert all("label" not in item for item in result[:-1])
        assert all(item["status"] != "resolved" for item in result[:-1])


@pytest.mark.parametrize("kind", ["fn  ", "en  "])
def test_native_body_definition_is_not_reused_for_a_note_in_another_section(kind):
    s = state()
    assert annotations(s, paragraph("Body text.", shape=1))[0]["label"] == "1."
    result = annotations(
        s,
        paragraph("Body text.")
        + record(71, control(kind), 1)
        + paragraph("Note text.", level=2, shape=1),
    )
    assert result[0]["status"] == "unsupported_owner"
    assert "label" not in result[0]
    assert (
        annotations(s, paragraph("Body text.", shape=1))[0]["status"]
        == "missing_context"
    )


def test_native_caption_does_not_count_as_table_cell():
    data = table([(0, 0, 1, 1, paragraph("cell", level=2, shape=1))], 1, 1)
    split = next(r.offset for r in records(data, "s") if r.tag == 77)
    data = data[:split] + paragraph("caption", level=2, shape=1) + data[split:]
    result = annotations(state(), paragraph("parent") + data)
    assert [a["status"] for a in result] == ["unsupported_owner", "missing_context"]


def test_native_range_records_do_not_claim_revision_view_labels():
    result = annotations(state(), paragraph("x", shape=1) + record(70, bytes(12), 1))
    assert result[0]["status"] == "revision_context"
    assert "label" not in result[0]



def test_formatting_history_does_not_clear_an_earlier_structural_counter_context():
    numbering = state()
    character = paragraph("item", shape=1) + record(
        70, struct.pack("<III", 0, 4, 0x12000001), 1
    )
    first = annotations(numbering, character, formatting_history=True)[0]
    assert first["label"] == "1."
    structural = paragraph("item", shape=1) + record(
        70, struct.pack("<III", 0, 4, 0x11000001), 1
    )
    assert annotations(numbering, structural)[0]["status"] == "revision_context"
    result = annotations(numbering, character, formatting_history=True)
    assert result[0]["status"] == "revision_context"
    assert "label" not in result[0]


def test_native_selection_and_unknown_formats_remain_explicit():
    s = state()
    roots = tree(list(records(paragraph("x", shape=1), "s")))
    result = s.section(
        roots,
        "s",
        context_complete=False,
        revision_context=False,
        reserve=lambda item: None,
    )
    assert result[0]["status"] == "missing_context"
    s = state()
    s.info.numberings[0] = Numbering((NumberLevel(0x1FE0, 0, "^1.", 1),), 0)
    result = annotations(s, paragraph("x", shape=1))
    assert result[0]["status"] == "unsupported_format"
    assert result[0]["format"] == "^1."
    assert "label" not in result[0]


def test_native_parser_annotations_selection_and_reuse(tmp_path):
    import json

    import jsonschema

    from openhanji.parsers.hwp import HwpParser
    from tests.helpers.hwp_fixtures import make_hwp
    from tests.unit.test_hwp_docinfo import numbering
    from tests.unit.test_rich_document import SCHEMA

    shape = struct.pack("<I", 2 << 23) + bytes(26) + struct.pack("<H", 1) + bytes(22)
    path = make_hwp(
        tmp_path / "numbered.hwp",
        body={0: paragraph("one"), 1: paragraph("two")},
        docinfo=record(23, numbering()) + record(25, shape),
    )
    parser = HwpParser()
    doc = parser.parse(path)
    assert [s.annotations[0]["label"] for s in doc.sections] == ["1.", "2."]
    assert doc.to_text() == "one\ntwo"
    assert doc.to_markdown() == "1. one\n\n1. two"
    jsonschema.validate(json.loads(doc.to_json(schema_version=2)), SCHEMA)
    selected = list(parser.iter_sections(path, section_indices=frozenset({1})))
    assert selected[0].annotations[0]["status"] == "missing_context"
    assert parser.parse(path).sections[0].annotations[0]["label"] == "1."


def test_native_global_start_is_preserved_separately_from_level_starts():
    from openhanji.parsers.hwp_support import numbering as decode
    from tests.unit.test_hwp_docinfo import numbering

    data = bytearray(numbering())
    struct.pack_into("<H", data, len(data) - 30, 9)
    decoded = decode(next(records(record(23, data), "DocInfo")), 0x05000302)
    assert decoded.start == 9
    assert decoded.levels[0].start == 1


def test_native_uninterpreted_record_subtrees_do_not_claim_numbering():
    body = (
        record(100, b"", 0)
        + paragraph("unknown", level=1, shape=1)
        + paragraph("body", shape=1)
    )
    result = annotations(state(), body)
    assert [a["status"] for a in result] == ["unsupported_owner", "missing_context"]
