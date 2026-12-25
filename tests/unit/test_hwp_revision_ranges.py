"""HWP text history retains source positions and projects verified ranges."""

import json
import struct

import pytest

import openhanji
from tests.helpers.hwp_fixtures import (
    anchor,
    control,
    make_hwp,
    numbering,
    paragraph,
    raw_deflate,
    record,
    string,
)
from tests.unit.test_rich_document import VALIDATOR


def tracked_document(
    tmp_path, *, ranges=None, history="oldnew\r", body="new\r", author_tail=bytes(8)
):
    definitions = b"".join(
        record(96, struct.pack("<I5HHHII", kind, 2026, 6, 15, 4, 30, 1, 0, 0, hide))
        for kind, hide in [(17, 1), (16, 0)]
    ) + record(97, struct.pack("<I", 6) + "Author".encode("utf-16le") + author_tail)
    ranges = [(0, 3, 0x11000001), (3, 6, 0x10000002)] if ranges is None else ranges
    data = bytearray(paragraph(history))
    struct.pack_into("<H", data, 4 + 14, len(ranges))
    data += record(70, b"".join(struct.pack("<III", *r) for r in ranges), 1)
    return make_hwp(
        tmp_path / "tracked.hwp",
        body={0: paragraph(body)},
        docinfo=definitions,
        flags=1 << 14,
        assets={"ViewText/Section0": raw_deflate(bytes(data))},
    )


def test_native_section_history_preserves_source_and_projects_views(tmp_path):
    path = tracked_document(
        tmp_path,
        author_tail=struct.pack("<II", 1, 0),
        ranges=[(0, 3, 0x11000001), (0, 6, 0x0200FFFF), (3, 6, 0x10000002), (5, 6, 0)],
    )
    original = path.read_bytes()
    doc = openhanji.open(path, strict=True)
    author = next(a for a in doc.sections[0].annotations if a.get("record_tag") == 97)
    ordinary = next(
        a for a in doc.sections[0].annotations if a["type"] == "paragraph_range"
    )
    assert ordinary["ranges"] == [
        {"start": 0, "end": 6, "kind": 2, "data": 65535},
        {"start": 5, "end": 6, "kind": 0, "data": 0},
    ]
    assert author["revision_metadata"]["mark"] is True
    assert author["revision_metadata"]["decoded_prefix_bytes"] == 24
    before = doc.to_json(schema_version=2)
    assert doc.sections[0].source_path == "ViewText/Section0"
    assert doc.paragraphs[0].text == "oldnew"
    for view, expected in [("final", "new"), ("original", "old"), ("all", "oldnew")]:
        assert doc.to_text(revision_view=view) == expected
        assert doc.to_markdown(revision_view=view) == expected
    ranges = doc.paragraphs[0].runs[0].revision["ranges"]
    assert ranges[0]["change_id"] == "1"
    assert (ranges[0]["start"], ranges[0]["end"]) == (0, 3)
    assert "id" not in ranges[0]
    VALIDATOR.validate(json.loads(before))
    assert doc.to_json(schema_version=2) == before
    assert path.read_bytes() == original


@pytest.mark.parametrize(
    "start,end,tag,supported",
    [
        (6, 7, 0x12000000, True),
        (0, 1, 0x12000000, False),
        (6, 7, 0x13000000, False),
        (6, 7, 0x10000000, False),
        (6, 7, 0x12000009, False),
    ],
)
def test_unassigned_range_in_text_history_requires_a_character_terminator(
    tmp_path, start, end, tag, supported
):
    doc = openhanji.open(tracked_document(
        tmp_path,
        ranges=[(0, 3, 0x11000001), (3, 6, 0x10000002), (start, end, tag)],
    ))
    assert doc.sections[0].source_path == (
        "ViewText/Section0" if supported else "BodyText/Section0"
    )
    assert doc.to_text() == "new"
    assert doc.to_text(revision_view="original") == ("old" if supported else "new")
    if supported:
        annotation = next(
            item for item in doc.sections[0].annotations
            if item.get("element_type") == "native_range_record"
        )
        assert annotation["ranges"][-1] == {
            "start": 6, "end": 7, "kind_raw": 18, "change_id": "0",
            "scope": "paragraph_end", "status": "unassigned",
        }


@pytest.mark.parametrize(
    "ranges,history",
    [
        ([(6, 7, 0x12000000)], "oldnew\r"),
        ([(0, 8, 0x11000001)], "oldnew\r"),
        ([(0, 100, 0x11000001)], "oldnew\r"),
        ([(1, 2, 0x11000001)], "😀new\r"),
        ([(0, 3, 0x11000002)], "oldnew\r"),
        ([(0, 3, 0x11000009)], "oldnew\r"),
        ([(0, 3, 0x12000001)], "oldnew\r"),
    ],
)
def test_unverified_native_history_keeps_existing_body_source(
    tmp_path, ranges, history
):
    doc = openhanji.open(tracked_document(tmp_path, ranges=ranges, history=history))
    assert doc.sections[0].source_path == "BodyText/Section0"
    assert doc.to_text() == "new"
    assert any("HWP history" in d.message for d in doc.report.diagnostics)
    assert not any(
        "without verified ranges" in d.message for d in doc.report.diagnostics
    )


def test_native_ranges_keep_utf16_positions_around_surrogate_pairs(tmp_path):
    doc = openhanji.open(
        tracked_document(
            tmp_path,
            history="😀oldnew\r",
            body="😀new\r",
            ranges=[(2, 5, 0x11000001), (5, 8, 0x10000002)],
        )
    )
    assert doc.to_text() == "😀new"
    assert doc.to_text(revision_view="original") == "😀old"
    assert doc.paragraphs[0].runs[1].revision["ranges"][0]["start"] == 2


def test_unknown_native_range_visibility_does_not_enable_history(tmp_path):
    import zlib

    import olefile

    from tests.helpers.hwp_fixtures import write_ole

    path = tracked_document(tmp_path)
    with olefile.OleFileIO(path) as ole:
        streams = {"/".join(p): ole.openstream(p).read() for p in ole.listdir()}
    data = bytearray(zlib.decompress(streams["DocInfo"], -15))
    struct.pack_into("<I", data, 4 + 22, 2)
    streams["DocInfo"] = raw_deflate(bytes(data))
    write_ole(path, streams)
    doc = openhanji.open(path)
    assert doc.sections[0].source_path == "BodyText/Section0"
    assert doc.to_text() == "new"


def test_unverified_author_layout_remains_partial_in_strict_mode(tmp_path):
    path = tracked_document(tmp_path)
    doc = openhanji.open(path)
    author = next(a for a in doc.sections[0].annotations if a.get("record_tag") == 97)
    assert [d.source for d in doc.report.diagnostics] == [author["source_ref"]]
    with pytest.raises(openhanji.UnknownRecordError, match="tag 97"):
        openhanji.open(path, strict=True)


def test_tracked_change_without_range_keeps_its_definition(tmp_path):
    path = tracked_document(
        tmp_path, author_tail=struct.pack("<II", 1, 0), ranges=[(0, 3, 0x11000001)]
    )
    doc = openhanji.open(path)
    assert doc.report.status == "partial"
    assert any(
        a.get("record_tag") == 96 and a["revision_id"] == "2"
        for a in doc.sections[0].annotations
    )
    with pytest.raises(openhanji.UnknownRecordError, match="without verified ranges"):
        openhanji.open(path, strict=True)


def test_native_history_range_budget_propagates_without_body_fallback():
    from openhanji.parsers.hwp import tree
    from openhanji.parsers.hwp_records import Limits, records
    from openhanji.parsers.hwp_revisions import section_history

    raw = bytearray(paragraph("old\r"))
    struct.pack_into("<H", raw, 4 + 14, 1)
    raw += record(70, struct.pack("<III", 0, 3, 0x11000001), 1)
    definitions = [
        {
            "record_tag": 96,
            "revision_id": "1",
            "revision_metadata": {
                "kind_raw": 17,
                "hide_raw": 0,
                "author_status": "resolved",
            },
        }
    ]

    def reserve(size):
        assert size > 0
        raise openhanji.NotSupportedError("test metadata limit")

    with pytest.raises(openhanji.NotSupportedError, match="test metadata limit"):
        section_history(
            tree(list(records(bytes(raw), "ViewText/Section0"))),
            definitions,
            Limits(),
            lambda: None,
            reserve,
        )


def test_tracking_flag_alone_does_not_select_a_different_source_stream(tmp_path):
    doc = openhanji.open(tracked_document(tmp_path, ranges=[]))
    assert doc.sections[0].source_path == "BodyText/Section0"
    assert doc.to_text(revision_view="all") == "new"


def test_native_overlapping_intervals_preserve_each_stored_change(tmp_path):
    doc = openhanji.open(
        tracked_document(tmp_path, ranges=[(0, 4, 0x11000001), (2, 6, 0x10000002)])
    )
    assert doc.to_text() == "ew"
    assert doc.to_text(revision_view="original") == "ol"
    assert doc.to_text(revision_view="all") == "oldnew"
    assert len(doc.paragraphs[0].runs[1].revision["ranges"]) == 2


def test_native_history_preserves_borrowed_stream_position_and_ownership(tmp_path):
    import io

    stream = io.BytesIO(tracked_document(tmp_path).read_bytes())
    stream.seek(9)
    doc = openhanji.open(stream)
    assert doc.to_text(revision_view="original") == "old"
    assert stream.tell() == 9 and not stream.closed


def test_native_history_decode_rechecks_cancellation():
    from openhanji.parsers.hwp import tree
    from openhanji.parsers.hwp_records import Limits, records
    from openhanji.parsers.hwp_revisions import section_history

    calls = 0

    def checkpoint():
        nonlocal calls
        calls += 1
        if calls == 6:
            raise openhanji.ExtractionCancelledError("cancelled")

    roots = tree(
        list(records(paragraph("long text" * 1000 + "\r"), "ViewText/Section0"))
    )
    with pytest.raises(openhanji.ExtractionCancelledError):
        section_history(roots, [], Limits(), checkpoint, lambda size: None)
    assert calls == 6


def history_archive(tmp_path, source, *, body="new\r"):
    import olefile

    from tests.helpers.hwp_fixtures import write_ole

    path = tracked_document(tmp_path, body=body)
    with olefile.OleFileIO(path) as ole:
        streams = {"/".join(p): ole.openstream(p).read() for p in ole.listdir()}
    streams["ViewText/Section0"] = raw_deflate(source)
    return write_ole(path, streams)


def range_paragraph(text, ranges, level=0):
    data = bytearray(paragraph(text, level))
    struct.pack_into("<H", data, 4 + 14, len(ranges))
    return bytes(data) + record(
        70, b"".join(struct.pack("<III", *r) for r in ranges), level + 1
    )


@pytest.mark.parametrize(
    "shape,tag,size", [("$ell", 80, 60), ("$arc", 81, 25), ("$pol", 82, 8)]
)
@pytest.mark.parametrize("layout", ["valid", "count", "order"])
def test_drawing_history_requires_validated_text_ownership(
    tmp_path, shape, tag, size, layout
):
    from tests.helpers.hwp_fixtures import anchor, drawing, shape_component

    header = record(72, struct.pack("<iI", 2 if layout == "count" else 1, 0), 3)
    text = range_paragraph("oldnew\r", [(0, 3, 0x11000001), (3, 6, 0x10000002)], 3)
    definition = record(tag, bytes(size), 3)
    content = (
        definition + header + text if layout == "order" else header + text + definition
    )
    source = paragraph(anchor("gso ") + b"\r\0") + drawing(
        shape_component(shape, content, root=True)
    )
    doc = openhanji.open(history_archive(tmp_path, source, body="fallback\r"))
    if layout == "valid":
        assert doc.sections[0].source_path == "ViewText/Section0"
        (owner,) = doc.sections[0].blocks
        assert owner.children[0].text == "oldnew"
        assert doc.to_text() == "new"
        assert doc.to_text(revision_view="original") == "old"
        assert doc.to_text(revision_view="all") == "oldnew"
    else:
        assert doc.sections[0].source_path == "BodyText/Section0"
        assert doc.to_text() == doc.to_text(revision_view="original") == "fallback"
        assert any(
            "unknown drawing paragraph owner" in diagnostic.message
            for diagnostic in doc.report.diagnostics
        )


def test_native_revision_covers_whole_table_and_its_paragraph_break(tmp_path):
    from tests.helpers.hwp_fixtures import anchor, table

    source = range_paragraph(anchor("tbl ") + b"\r\0", [(0, 9, 0x11000001)])
    source += table([(0, 0, 1, 1, paragraph("cell\r", 2))], 1, 1)
    source += merged_paragraph("following\r")
    doc = openhanji.open(history_archive(tmp_path, source))
    assert doc.sections[0].source_path == "ViewText/Section0"
    assert len(doc.tables) == 1
    assert len(list(doc._revision_projection("final").iter_tables())) == 0
    assert len(list(doc._revision_projection("original").iter_tables())) == 1
    assert doc.to_text() == "following"
    assert "cell" in doc.to_text(revision_view="all")


def test_native_inserted_paragraph_break_joins_only_in_original_view(tmp_path):
    source = range_paragraph("left\r", [(4, 5, 0x10000002)]) + paragraph("right\r")
    doc = openhanji.open(history_archive(tmp_path, source))
    assert doc.to_text() == "left\nright"
    assert doc.to_text(revision_view="original") == "leftright"
    assert doc.to_text(revision_view="all") == "left\nright"


def test_native_revision_breaks_do_not_join_across_table_cell_owners(tmp_path):
    from tests.helpers.hwp_fixtures import anchor, table

    first = range_paragraph("left\r", [(4, 5, 0x11000001)], 2)
    source = paragraph(anchor("tbl ") + b"\r\0")
    source += table([(0, 0, 1, 1, first), (1, 0, 1, 1, paragraph("right\r", 2))], 1, 2)
    doc = openhanji.open(history_archive(tmp_path, source))
    assert doc.sections[0].source_path == "ViewText/Section0"
    projected = doc._revision_projection("final")
    assert [cell.text for cell in projected.tables[0].rows[0].cells] == [
        "left",
        "right",
    ]
    assert doc.to_text() == "left\tright"


def test_native_deleted_picture_keeps_source_occurrence(tmp_path):
    from tests.helpers.hwp_fixtures import anchor, picture

    source = range_paragraph(anchor("gso ") + b"\r\0", [(0, 8, 0x11000001)])
    source += picture()
    doc = openhanji.open(history_archive(tmp_path, source))
    assert len(list(doc.iter_images())) == 1
    assert len(list(doc._revision_projection("final").iter_images())) == 0
    assert len(list(doc._revision_projection("original").iter_images())) == 1


@pytest.mark.parametrize("merged", [False, True])
def test_native_revisions_join_paragraphs_within_the_same_cell(tmp_path, merged):
    from openhanji.parsers.hwp_records import records
    from tests.helpers.hwp_fixtures import anchor, table

    content = range_paragraph(
        "oldnew\r",
        [(0, 3, 0x11000001), (3, 6, 0x10000002), (6, 7, 0x11000001)],
        2,
    ) + (merged_paragraph if merged else paragraph)("tail\r", 2)
    cell_table = bytearray(
        table(
            [(0, 0, 1, 1, content), (1, 0, 1, 1, paragraph("neighbor\r", 2))],
            1,
            2,
        )
    )
    list_header = next(r for r in records(bytes(cell_table), "fixture") if r.tag == 72)
    struct.pack_into("<H", cell_table, list_header.offset + 4, 2)
    source = paragraph(anchor("tbl ") + b"\r\0") + bytes(cell_table)
    doc = openhanji.open(history_archive(tmp_path, source))
    assert doc.to_text() == "newtail\tneighbor"
    assert doc.to_text(revision_view="original") == "old\ntail\tneighbor"
    assert doc.tables[0].rows[0].cells[0].text == "oldnew\ntail"
    for view in ["final", "original"]:
        cells = doc._revision_projection(view).tables[0].rows[0].cells
        assert cells[1].text == "neighbor"


def test_native_empty_paragraph_retains_its_implicit_revised_terminator(tmp_path):
    header = bytearray(paragraph("")[:28])
    struct.pack_into("<I", header, 4, 1)
    struct.pack_into("<H", header, 4 + 14, 1)
    source = bytes(header) + record(70, struct.pack("<III", 0, 1, 0x10000002), 1)
    source += paragraph("following\r")
    doc = openhanji.open(history_archive(tmp_path, source))
    first, following = doc.sections[0].blocks
    assert first.text == ""
    boundary = first.runs[0]
    assert boundary.semantic["type"] == "paragraph_end"
    assert boundary.semantic["next_source_ref"] == following.source_ref
    assert boundary.revision["ranges"][0]["kind"] == "insert"
    assert doc.to_text(revision_view="original") == "following"


def test_native_history_rejects_unknown_paragraph_owners_atomically(tmp_path):
    from tests.helpers.hwp_fixtures import control

    source = range_paragraph("oldnew\r", [(0, 3, 0x11000001)])
    source += record(71, control("unkn"), 1) + paragraph("unknown owner\r", 2)
    doc = openhanji.open(history_archive(tmp_path, source))
    assert doc.sections[0].source_path == "BodyText/Section0"
    assert doc.to_text() == "new"
    assert any(
        "unknown control paragraph owner" in d.message for d in doc.report.diagnostics
    )
    assert not any(
        a.get("element_type") == "native_range_record"
        for a in doc.sections[0].annotations
    )


def test_native_formatting_ranges_are_retained_without_applying_history(tmp_path):
    import olefile

    from tests.helpers.hwp_fixtures import write_ole

    path = history_archive(tmp_path, range_paragraph("source\r", [(0, 6, 0x12000003)]))
    with olefile.OleFileIO(path) as ole:
        streams = {"/".join(p): ole.openstream(p).read() for p in ole.listdir()}
    import zlib

    change = struct.pack("<I5HHHI", 18, 2026, 6, 15, 4, 30, 1, 0, 4) + bytes(8)
    streams["DocInfo"] = raw_deflate(
        zlib.decompress(streams["DocInfo"], -15) + record(96, change)
    )
    write_ole(path, streams)
    doc = openhanji.open(path)
    assert doc.sections[0].source_path == "ViewText/Section0"
    source = next(
        a
        for a in doc.sections[0].annotations
        if a.get("element_type") == "native_range_record"
    )
    assert source["ranges"] == [
        {"start": 0, "end": 6, "kind_raw": 18, "change_id": "3"}
    ]
    assert bytes.fromhex(source["payload_hex"]) == struct.pack("<III", 0, 6, 0x12000003)
    assert all(run.revision is None for p in doc.paragraphs for run in p.runs)
    for view in ["all", "final", "original"]:
        assert doc.to_text(revision_view=view) == "source"


def revision_font_and_mappings(changes, *, numbered=False):
    counts = [0] * 18
    counts[2] = 1
    counts[9] = 2
    if numbered:
        counts[11] = 1
        counts[13] = 2
    counts[16:] = [changes, 1]
    return record(17, struct.pack("<18I", *counts)) + record(
        19, b"\0" + string("Arial")
    )


def formatting_document(
    tmp_path, kind, shared, *, flags=3, end=4, align=12, prior=0, unassigned=False
):
    chars = b"".join(
        record(21, bytes(42) + struct.pack("<iI", 1000, bits) + bytes(24))
        for bits in (0, flags)
    )
    previous = (
        struct.pack("<I", (2 << 23) | prior)
        + bytes(26)
        + struct.pack("<H", 1)
        + bytes(22)
    )
    current = bytearray(previous)
    struct.pack_into("<I", current, 0, (2 << 23) | align)
    struct.pack_into("<i", current, 20, 1200)
    paras = record(25, previous) + record(25, bytes(current))
    change = record(
        96, struct.pack("<I5HHHIII", kind, 2026, 12, 15, 4, 21, 1, 0, 4, 0, 0)
    )
    author = record(
        97,
        struct.pack("<I", 9)
        + "OpenHanji".encode("utf-16le")
        + struct.pack("<II", 1, 0),
    )
    header = bytearray(paragraph("Read\r", shape=1, runs=[(0, 1)]))
    struct.pack_into("<H", header, 4 + 14, 1)
    identifiers = [1]
    if shared:
        identifiers.append(1)
    if unassigned:
        identifiers.append(0)
    source = b"".join(
        header + record(70, struct.pack("<III", 0, end, kind << 24 | identifier), 1)
        for identifier in identifiers
    )
    path = make_hwp(
        tmp_path / "formatting.hwp",
        body={0: paragraph("Read\r", shape=1, runs=[(0, 1)])},
        docinfo=revision_font_and_mappings(1, numbered=True)
        + chars
        + record(23, numbering())
        + paras
        + change
        + author,
        flags=1 << 14,
        assets={"ViewText/Section0": raw_deflate(bytes(source))},
    )
    return openhanji.open(path, strict=not unassigned)


@pytest.mark.parametrize("end", [4, 5])
def test_unassigned_formatting_preserves_independent_snapshot(tmp_path, end):
    doc = formatting_document(tmp_path, 18, False, end=end, unassigned=True)
    assert doc.report.status == "partial"
    original = doc._revision_projection("original")
    assert [p.runs[0].bold for p in original.paragraphs] == [False, True]
    assert doc.paragraphs[1].runs[0].revision is None
    assert any(
        r.get("status") == "unassigned" and r["change_id"] == "0"
        for a in doc.sections[0].annotations for r in a.get("ranges", [])
    )
    VALIDATOR.validate(json.loads(doc.to_json(schema_version=2)))


@pytest.mark.parametrize("kind", [18, 19])
def test_formatting_changes_preserve_list_numbers(tmp_path, kind):
    doc = formatting_document(tmp_path, kind, shared=True)
    before = doc.to_json(schema_version=2)
    for view in ("final", "original", "all"):
        assert doc.to_text(numbering="source", revision_view=view) == "1. Read\n2. Read"
    VALIDATOR.validate(json.loads(before))
    assert doc.to_json(schema_version=2) == before


@pytest.mark.parametrize("flags,end", [(1, 4), (2, 4), (3, 4), (3, 5)])
@pytest.mark.parametrize("shared", [False, True])
def test_character_history_restores_run_formatting(tmp_path, flags, end, shared):
    doc = formatting_document(tmp_path, 18, shared, flags=flags, end=end)
    original = doc._revision_projection("original")
    assert len(doc.paragraphs) == (2 if shared else 1)
    for current, prior in zip(doc.paragraphs, original.paragraphs, strict=True):
        run = current.runs[0]
        assert (run.italic, run.bold) == (bool(flags & 1), bool(flags & 2))
        assert not prior.runs[0].italic and not prior.runs[0].bold
        assert current.align == prior.align == "center"
        assert current.text == prior.text == "Read"


@pytest.mark.parametrize(
    "align,prior,expected",
    [
        (12, 0, ("center", "justify")),
        (0, 0, ("justify", "justify")),
        (16, 20, ("distribute", "distribute")),
    ],
)
@pytest.mark.parametrize("shared", [False, True])
def test_paragraph_history_restores_alignment(tmp_path, align, prior, expected, shared):
    doc = formatting_document(tmp_path, 19, shared, align=align, prior=prior)
    original = doc._revision_projection("original")
    assert len(doc.paragraphs) == (2 if shared else 1)
    for current, previous in zip(doc.paragraphs, original.paragraphs, strict=True):
        assert (current.align, previous.align) == expected
        assert previous.formatting["paragraph_shape_id"] == "0"
        assert current.text == previous.text == "Read"
        assert current.runs[0].italic and current.runs[0].bold
        assert previous.runs[0].italic and previous.runs[0].bold


@pytest.mark.parametrize("kind", [18, 19])
@pytest.mark.parametrize("owner", ["cell", "rectangle", "fn  ", "en  ", "head", "foot"])
def test_owned_formatting_history_preserves_neighbor_properties(
    tmp_path, kind, owner
):
    from tests.helpers.hwp_fixtures import (
        anchor,
        control,
        drawing,
        table,
        textbox_component,
    )

    chars = b"".join(
        record(21, bytes(42) + struct.pack("<iI", 1000, flags) + bytes(24))
        for flags in (0, 1)
    )
    paras = b"".join(
        record(25, struct.pack("<I", align) + bytes(50)) for align in (0, 12)
    )
    change = record(
        96, struct.pack("<I5HHHIII", kind, 2026, 12, 15, 4, 21, 1, 0, 4, 0, 0)
    )
    author = record(
        97, struct.pack("<I", 9) + "OpenHanji".encode("utf-16le") + bytes(8)
    )
    level = 3 if owner == "rectangle" else 2
    changed = bytearray(paragraph("Read\r", level, shape=1, runs=[(0, 1)]))
    struct.pack_into("<H", changed, 4 + 14, 1)
    changed += record(70, struct.pack("<III", 0, 5, kind << 24 | 1), level + 1)
    neighbor = paragraph("Neighbor\r", level, shape=1, runs=[(0, 1)])
    if owner == "cell":
        source = paragraph(anchor("tbl ") + b"\r\0") + table(
            [(0, 0, 1, 1, bytes(changed)), (1, 0, 1, 1, neighbor)], 1, 2,
        )
    elif owner == "rectangle":
        source = paragraph(anchor("gso ") + b"\r\0") + drawing(
            textbox_component(bytes(changed) + neighbor, level=2, root=True)
        )
    else:
        source = (
            paragraph(anchor(owner, 16 if owner in {"head", "foot"} else 17) + b"\r\0")
            + record(71, control(owner) + bytes(12), 1)
            + record(72, struct.pack("<II", 2, 0), 2)
            + bytes(changed) + neighbor
        )
    path = make_hwp(
        tmp_path / "cell-formatting.hwp",
        body={0: source}, docinfo=chars + paras + change + author,
        flags=1 << 14, assets={"ViewText/Section0": raw_deflate(source)},
    )
    original = path.read_bytes()
    doc = openhanji.open(path)
    before = doc.to_json(schema_version=2)
    for view in ("final", "original", "all"):
        projected = doc._revision_projection(view)
        if owner == "cell":
            paragraphs = [cell.blocks[0] for cell in projected.tables[0].rows[0].cells]
        elif owner == "rectangle":
            paragraphs = next(
                visit.node.children for visit in projected.walk()
                if isinstance(visit.node, openhanji.Drawing)
            )
        elif owner in {"head", "foot"}:
            paragraphs = (
                projected.sections[0].headers if owner == "head"
                else projected.sections[0].footers
            )
        else:
            paragraphs = projected.paragraphs[0].runs[0].children
        assert [paragraph.text for paragraph in paragraphs] == ["Read", "Neighbor"]
        expected_italic = not (
            kind == 18 and view == "original"
        )
        assert paragraphs[0].runs[0].italic is expected_italic
        assert paragraphs[1].runs[0].italic is True
        assert paragraphs[0].align == (
            "justify" if kind == 19 and view == "original" else "center"
        )
        assert paragraphs[1].align == "center"
    assert doc.to_json(schema_version=2) == before
    assert path.read_bytes() == original


@pytest.mark.parametrize("start", [2, 3])
def test_character_shape_across_deleted_text(tmp_path, start):
    chars = b"".join(
        record(21, bytes(42) + struct.pack("<iI", 1000, flags) + bytes(24))
        for flags in (0, 2)
    )
    change = record(
        96, struct.pack("<I5HHHIII", 18, 2026, 12, 15, 4, 21, 1, 0, 4, 0, 0)
    )
    deletion = record(96, struct.pack("<I5HHHII", 17, 2026, 12, 15, 4, 22, 1, 0, 0, 1))
    author = record(
        97,
        struct.pack("<I", 6) + "Author".encode("utf-16le") + struct.pack("<II", 1, 0),
    )
    source = bytearray(paragraph("Old title\r", runs=[(0, 1)]))
    struct.pack_into("<H", source, 4 + 14, 2)
    source += record(70, struct.pack("<6I", 0, 3, 0x11000002, start, 9, 0x12000001), 1)
    path = make_hwp(
        tmp_path / "title.hwp",
        body={0: paragraph(" title\r")},
        docinfo=revision_font_and_mappings(2) + chars + change + deletion + author,
        flags=1 << 14,
        assets={"ViewText/Section0": raw_deflate(bytes(source))},
    )
    doc = openhanji.open(path, strict=True)
    original = doc._revision_projection("original").paragraphs[0]
    assert doc.to_text() == " title"
    assert doc.to_text(revision_view="original") == "Old title"
    assert all(run.bold for run in doc.paragraphs[0].runs)
    assert "".join(run.text for run in original.runs if run.bold) == "Old"[:start]
    plain = "".join(run.text for run in original.runs if not run.bold)
    assert plain == "Old title"[start:]


@pytest.mark.parametrize(
    "kind,second_shape",
    [(18, 1), (18, 2), (18, 3), (18, 4), (19, 1), (19, 2), (19, 3), (19, 4)],
)
def test_shared_history_validates_character_and_paragraph_shapes(
    tmp_path, kind, second_shape
):
    chars = b"".join(
        record(21, bytes(42) + struct.pack("<iI", 1000, flags) + bytes(24))
        for flags in (0, 1, 2, 3)
    )
    change = record(
        96, struct.pack("<I5HHHIII", kind, 2026, 12, 17, 4, 21, 1, 0, 4, 0, 0)
    )
    author = record(
        97, struct.pack("<I", 9) + "OpenHanji".encode("utf-16le") + bytes(8)
    )
    source = bytearray()
    paras = b"".join(
        record(
            25, struct.pack("<I", flags) + bytes(26) + struct.pack("<H", 1) + bytes(22)
        )
        for flags in (0, 12, 4, 28, 2 << 23)
    )
    first_shape = 4 if second_shape == 4 else 1
    for text, shape in [("First", first_shape), ("Second", second_shape)]:
        paragraph_data = bytearray(paragraph(
            text + "\r", shape=shape if kind == 19 else 0,
            runs=[(0, shape if kind == 18 else 0)],
        ))
        struct.pack_into("<H", paragraph_data, 4 + 14, 1)
        paragraph_data += record(
            70, struct.pack("<III", 0, len(text) + 1, kind << 24 | 1), 1
        )
        source.extend(paragraph_data)
    path = make_hwp(
        tmp_path / "shared-formatting-history.hwp",
        body={0: bytes(source)},
        docinfo=chars + paras + record(23, numbering()) + change + author,
        flags=1 << 14, assets={"ViewText/Section0": raw_deflate(bytes(source))},
    )
    doc = openhanji.open(path)
    before = doc.to_json(schema_version=2)
    projected = doc._revision_projection("original")
    if second_shape == 1 or (kind == 18 and second_shape in {2, 3}):
        if kind == 18:
            assert all(
                not p.runs[0].italic and not p.runs[0].bold
                for p in projected.paragraphs
            )
            assert all(p.runs[0].revision for p in doc.paragraphs)
        else:
            assert all(p.align == "justify" for p in projected.paragraphs)
            assert all(
                p.formatting["paragraph_shape_id"] == "0" for p in projected.paragraphs
            )
    else:
        assert all(p.runs[0].revision is None for p in doc.paragraphs)
        assert not any(
            a.get("element_type") == "formatting_snapshot"
            for a in doc.sections[0].annotations
        )
        assert [p.align for p in projected.paragraphs] == [
            p.align for p in doc.paragraphs
        ]
        assert projected.to_markdown() == doc.to_markdown()
        assert any(
            "shared " in diagnostic.message and "history" in diagnostic.message
            for diagnostic in doc.report.diagnostics
        )
    assert projected.to_text() == doc.to_text()
    assert doc.to_json(schema_version=2) == before


@pytest.mark.parametrize("valid_history", [True, False])
def test_native_history_reads_bodytext_only_when_selected(tmp_path, valid_history):
    import olefile

    from tests.helpers.hwp_fixtures import write_ole

    path = tracked_document(
        tmp_path, ranges=None if valid_history else [(0, 3, 0x11000009)]
    )
    with olefile.OleFileIO(path) as ole:
        streams = {"/".join(p): ole.openstream(p).read() for p in ole.listdir()}
    streams["BodyText/Section0"] = b"invalid compressed body cache"
    write_ole(path, streams)
    if valid_history:
        doc = openhanji.open(path)
        assert doc.sections[0].source_path == "ViewText/Section0"
        assert doc.to_text() == "new"
    else:
        with pytest.raises(openhanji.CorruptedFileError):
            openhanji.open(path)


def test_native_multi_record_text_keeps_absolute_revision_positions(tmp_path):
    from openhanji.parsers.hwp_records import records

    data = range_paragraph("Aoldnew\r", [(1, 4, 0x11000001), (4, 7, 0x10000002)])
    source = []
    for item in records(data, "fixture"):
        if item.tag == 67:
            source.extend(
                record(67, text.encode("utf-16le"), item.level)
                for text in ["Aold", "new\r"]
            )
        else:
            source.append(record(item.tag, item.payload, item.level))
    doc = openhanji.open(history_archive(tmp_path, b"".join(source)))
    assert doc.to_text() == "Anew"
    assert doc.to_text(revision_view="original") == "Aold"
    assert doc.to_text(revision_view="all") == "Aoldnew"


def merged_paragraph(text, level=0):
    data = bytearray(paragraph(text, level))
    struct.pack_into("<H", data, 4 + 22, 1)
    return bytes(data)


@pytest.mark.parametrize("prefix", ["", "kept"])
@pytest.mark.parametrize("following", ["", "following"])
def test_native_deleted_paragraph_without_merged_successor(tmp_path, prefix, following):
    text = prefix + "removed\r"
    source = range_paragraph(text, [(len(prefix), len(text), 0x11000001)])
    source += paragraph(following + "\r")
    doc = openhanji.open(history_archive(tmp_path, source, body=following + "\r"))
    if prefix and following:
        assert doc.sections[0].source_path == "BodyText/Section0"
    else:
        assert doc.sections[0].source_path == "ViewText/Section0"
        before = doc.to_json(schema_version=2)
        assert doc.to_text() == prefix + following
        expected = prefix + "removed" + ("\n" + following if following else "")
        assert doc.to_text(revision_view="original") == expected
        assert doc.to_json(schema_version=2) == before


def test_native_merged_flag_requires_a_same_owner_deleted_terminator(tmp_path):
    source = bytearray(range_paragraph("oldnew\r", [(0, 3, 0x11000001)]))
    struct.pack_into("<H", source, 4 + 22, 1)
    doc = openhanji.open(history_archive(tmp_path, bytes(source)))
    assert doc.sections[0].source_path == "BodyText/Section0"
    assert doc.to_text() == "new"
    assert any(
        "inconsistent merged paragraph" in d.message for d in doc.report.diagnostics
    )


@pytest.mark.parametrize("tag", [0x11000001, 0x020000FF])
def test_native_range_metadata_limit_precedes_unbounded_range_materialization(tag):
    from openhanji.parsers.hwp import tree
    from openhanji.parsers.hwp_records import Limits, records
    from openhanji.parsers.hwp_revisions import section_history

    raw = range_paragraph(
        "x" * 2000 + "\r", [(i, i + 1, tag) for i in range(2000)]
    )
    roots = tree(list(records(raw, "ViewText/Section0")))
    definitions = [
        {
            "record_tag": 96,
            "revision_id": "1",
            "revision_metadata": {
                "kind_raw": 17,
                "hide_raw": 0,
                "author_status": "resolved",
            },
        }
    ]
    polls = 0
    reserved = 0

    def checkpoint():
        nonlocal polls
        polls += 1
        if polls == 100:
            raise RuntimeError(
                "range materialization exceeded the byte-budget work bound"
            )

    def reserve(size):
        nonlocal reserved
        reserved += size
        if reserved > 1000:
            raise openhanji.NotSupportedError("range metadata byte limit")

    with pytest.raises(openhanji.NotSupportedError, match="range metadata byte limit"):
        section_history(roots, definitions, Limits(), checkpoint, reserve)
    assert polls < 100


def test_discarded_native_history_metadata_does_not_consume_fallback_budget(
    tmp_path, monkeypatch
):
    from openhanji.parsers import hwp

    contexts = []
    initialize = hwp.Context.__init__

    def capture(self, *args, **kwargs):
        initialize(self, *args, **kwargs)
        contexts.append(self)

    monkeypatch.setattr(hwp.Context, "__init__", capture)
    supported = range_paragraph("oldnew\r", [(0, 3, 0x11000001)])
    unsupported = range_paragraph("oldnew\r", [(0, 3, 0x11000009)])
    body = "b" * 10000 + "\r"
    first = history_archive(tmp_path, unsupported + supported * 3, body=body)
    assert openhanji.open(first).to_text() == body[:-1]
    budget = contexts[-1].total_bytes + 32
    last = history_archive(tmp_path, supported * 3 + unsupported, body=body)
    doc = openhanji.open(
        last,
        options=openhanji.ParseOptions(
            limits=openhanji.ResourceLimits(document_bytes=budget)
        ),
    )
    assert doc.sections[0].source_path == "BodyText/Section0"
    assert doc.to_text() == body[:-1]
    assert contexts[-1].total_bytes <= budget
    assert any(
        "unresolved range" in diagnostic.message
        for diagnostic in doc.report.diagnostics
    )


def test_native_history_metadata_failure_does_not_read_bodytext(tmp_path, monkeypatch):
    from openhanji.parsers import hwp

    read = hwp.Context.read
    streams = []
    error = openhanji.NotSupportedError("revision metadata allocation limit")

    def capture(self, path, *args, **kwargs):
        streams.append(path)
        return read(self, path, *args, **kwargs)

    def reject(self, size):
        raise error

    monkeypatch.setattr(hwp.Context, "read", capture)
    monkeypatch.setattr(hwp.Context, "reserve_history", reject)
    with pytest.raises(openhanji.NotSupportedError) as caught:
        openhanji.open(tracked_document(tmp_path))
    assert caught.value is error and "ViewText/Section0" in streams
    assert "BodyText/Section0" not in streams


def test_native_range_reservations_equal_retained_metadata_without_double_charge():
    from openhanji.parsers.hwp import tree
    from openhanji.parsers.hwp_records import Limits, records
    from openhanji.parsers.hwp_revisions import section_history

    roots = tree(
        list(
            records(
                range_paragraph(
                    "abc\r", [(0, 2, 0x11000001), (1, 3, 0x11000001), (0, 3, 0)]
                ),
                "ViewText/Section0",
            )
        )
    )
    definitions = [
        {
            "record_tag": 96,
            "revision_id": "1",
            "revision_metadata": {
                "kind_raw": 17,
                "hide_raw": 0,
                "author_status": "resolved",
            },
        }
    ]
    charges = []
    history = section_history(
        roots, definitions, Limits(), lambda: None, charges.append
    )
    expected = sum(
        len(json.dumps(annotation).encode("utf-8"))
        for annotation in history.annotations
    )
    expected += sum(
        len(json.dumps(metadata).encode("utf-8"))
        for segments in history.paragraphs.values()
        for start, end, metadata in segments
    )
    assert sum(charges) == expected


def test_native_revision_projection_is_independent_of_range_record_order(tmp_path):
    from itertools import permutations

    ranges = [(0, 3, 0x11000001), (1, 5, 0x10000002), (4, 6, 0x11000001)]
    source = "ABCDEF"
    expected = {
        "all": source,
        "final": "".join(c for i, c in enumerate(source) if not (i < 3 or i >= 4)),
        "original": "".join(c for i, c in enumerate(source) if not 1 <= i < 5),
    }
    for ordered in permutations(ranges):
        path = tracked_document(tmp_path, history=source + "\r", ranges=list(ordered))
        original_bytes = path.read_bytes()
        doc = openhanji.open(path)
        assert doc.sections[0].source_path == "ViewText/Section0"
        before = doc.to_json(schema_version=2)
        VALIDATOR.validate(json.loads(before))
        for view, text in expected.items():
            assert doc.to_text(revision_view=view) == text
            assert doc.to_markdown(revision_view=view) == text
        assert doc.to_json(schema_version=2) == before
        assert path.read_bytes() == original_bytes


@pytest.mark.parametrize("kind", [0, 2, 255])
def test_paragraph_ranges_preserve_source_offsets_and_data(tmp_path, kind):
    body = bytearray(paragraph("text\r"))
    struct.pack_into("<H", body, 4 + 14, 1)
    value = 0xE5FFFF if kind else 0
    body += record(70, struct.pack("<III", 1, 4, kind << 24 | value), 1)

    shape = struct.pack("<I", 2 << 23) + bytes(26) + struct.pack("<H", 1) + bytes(22)
    info = record(23, numbering()) + record(25, shape)
    path = make_hwp(
        tmp_path / "range.hwp", docinfo=info, body={0: body + paragraph("more\r")}
    )
    doc = openhanji.open(path)
    assert doc.to_text() == "text\nmore"
    ranges = [a for a in doc.sections[0].annotations if a["type"] == "paragraph_range"]
    if kind == 255:
        assert doc.to_text(numbering="source") == "text\nmore"
        assert doc.report.status == "partial" and not ranges
    else:
        assert doc.report.status == "complete"
        assert doc.to_text(numbering="source") == "1. text\n2. more"
        assert ranges[0]["ranges"] == [
            {"start": 1, "end": 4, "kind": kind, "data": value}
        ]


@pytest.mark.parametrize("case", ["missing", "surrogate", "control"])
def test_invalid_paragraph_range_preserves_text(tmp_path, case):
    text = "😀text" if case == "surrogate" else "text"
    prefix = anchor("cold", 2) if case == "control" else b""
    body = bytearray(paragraph(prefix + (text + "\r").encode("utf-16le")))
    struct.pack_into("<H", body, 4 + 14, 1)
    if case != "missing":
        start, end = (0, 7) if prefix else (1, 4)
        body += record(70, struct.pack("<III", start, end, 0x0200FFFF), 1)
    if prefix:
        body += record(71, control("cold") + bytes(16), 1)
    path = make_hwp(tmp_path / "invalid.hwp", body={0: body})
    doc = openhanji.open(path)
    assert doc.to_text() == text
    assert doc.report.status == "partial"
    assert not any(a["type"] == "paragraph_range" for a in doc.sections[0].annotations)
    with pytest.raises(
        openhanji.UnknownRecordError, match="unsupported paragraph range"
    ):
        openhanji.open(path, strict=True)
