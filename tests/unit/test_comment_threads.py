import io
import json
import zipfile

import jsonschema
import pytest

import openhanji
from tests.unit.test_rich_document import SCHEMA


def archive(fields, links=""):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as output:
        output.writestr("Contents/section0.xml", f"<sec>{fields}</sec>")
        if links:
            output.writestr("Contents/memoExtended.xml", f"<memosEx>{links}</memosEx>")
    return data.getvalue()


def memo(identifier, body="comment", end=True):
    return (
        '<p><run><ctrl><fieldBegin type="MEMO" id="' + identifier + '">'
        '<parameters><stringParam name="Author">Writer</stringParam></parameters>'
        "<subList><p><run><t>" + body + "</t></run></p></subList>"
        "</fieldBegin></ctrl><t>anchor</t>"
        + (f'<ctrl><fieldEnd beginIDRef="{identifier}"/></ctrl>' if end else "")
        + "</run></p>"
    )


def test_explicit_comment_reply_links_keep_owned_bodies_out_of_body_exports():
    data = archive(
        memo("7", "root") + memo("8", "reply"),
        '<memo id="8" parentId="7"/>',
    )
    doc = openhanji.open(data, strict=True)
    comments = list(doc.iter_comments())
    assert [
        (c["comment_id"], c.get("parent_id"), c["thread_status"]) for c in comments
    ] == [("7", None, "root"), ("8", "7", "resolved")]
    assert [c["author"] for c in comments] == ["Writer", "Writer"]
    assert [c["text"] for c in comments] == ["root", "reply"]
    before = doc.to_json(schema_version=2)
    for view in ["all", "final", "original"]:
        assert doc.to_text(revision_view=view) == "anchor\nanchor"
        assert doc.to_markdown(revision_view=view) == "anchor\n\nanchor"
    assert doc.to_json(schema_version=2) == before
    jsonschema.validate(json.loads(before), SCHEMA)


@pytest.mark.parametrize(
    "links,status",
    [
        ('<memo id="8" parentId="9"/>', "missing"),
        ('<memo id="8" parentId="7"/><memo id="08" parentId="7"/>', "ambiguous"),
        ('<memo id="8" parentId="7"/><memo id="7" parentId="8"/>', "cyclic"),
        ('<memo id="8" parentId="8"/>', "cyclic"),
        ('<memo id="8" parentId="bad"/>', "invalid"),
    ],
)
def test_unresolved_thread_links_are_retained_diagnosed_and_strictly_rejected(
    links, status
):
    data = archive(memo("7") + memo("8"), links)
    doc = openhanji.open(data)
    reply = next(c for c in doc.iter_comments() if c["comment_id"] == "8")
    assert reply["thread_status"] == status
    if status == "missing":
        (issue,) = doc.report.diagnostics
        assert "parent" in issue.message
        assert issue.source_location["xml_path"] == "/memosEx/memo[0]"
    assert doc.to_text() == "anchor\nanchor"
    assert any(d.feature == "comment" for d in doc.report.diagnostics)
    with pytest.raises(openhanji.UnknownRecordError):
        openhanji.open(data, strict=True)


def test_reply_links_cannot_cross_owned_regions():
    data = archive(
        memo("7") + "<p><run><tbl><tr><tc>" + memo("8") + "</tc></tr></tbl></run></p>",
        '<memo id="8" parentId="7"/>',
    )
    doc = openhanji.open(data)
    assert (
        next(c for c in doc.iter_comments() if c["comment_id"] == "8")["thread_status"]
        == "cross_owner"
    )
    with pytest.raises(openhanji.UnknownRecordError):
        openhanji.open(data, strict=True)


def native_archive(
    tmp_path,
    *,
    missing_body=False,
    second_end=2,
    malformed_links=False,
    duplicate_number=False,
    recursive_body=False,
    nested_reply=False,
    other_owner=None,
    anchor_other=True,
    other_number=1,
    comment_section=None,
):
    import struct

    from tests.helpers.hwp_fixtures import (
        anchor,
        control,
        drawing,
        make_hwp,
        paragraph,
        raw_deflate,
        record,
        shape_component,
        string,
        textbox_component,
    )

    def field(identifier, number, level=1):
        return record(
            71,
            control("%unk")
            + struct.pack("<IB", 0x8001, 0)
            + string(f"MEMO/65535/{number}/0/0/Writer/\\;;")
            + struct.pack("<II", identifier, number),
            level,
        )

    def end(number):
        return (
            struct.pack("<H", 4) + b"em%\0" + bytes(4) + struct.pack("<IH", number, 4)
        )

    text = anchor("%%me", 3) + anchor("%%me", 3) + b"a\0" + end(1) + end(second_end)
    if other_owner and anchor_other:
        if other_owner in {"header", "footer"}:
            text += anchor("head" if other_owner == "header" else "foot", 16)
        else:
            text += anchor("fn  ", 17) if other_owner == "note" else anchor("gso ")
    body = (
        paragraph(text + b"\r\0") + field(7, 1) + field(8, 1 if duplicate_number else 2)
    )
    if other_owner:
        level = 3 if other_owner in {"textbox", "ellipse", "arc", "polygon"} else 2
        content = paragraph(
            anchor("%%me", 3) + b"x\0" + end(other_number) + b"\r\0", level
        ) + field(9, other_number, level + 1)
        if other_owner == "note":
            body += (
                record(71, control("fn  ") + bytes(12), 1)
                + record(72, bytes(8), 2)
                + content
            )
        elif other_owner in {"header", "footer"}:
            body += (
                record(
                    71,
                    control("head" if other_owner == "header" else "foot") + bytes(8),
                    1,
                )
                + record(72, bytes(8), 2)
                + content
            )
        elif other_owner == "textbox":
            body += drawing(textbox_component(content, level=2, root=True))
        elif other_owner in {"ellipse", "arc", "polygon"}:
            shape, tag, payload = {
                "ellipse": ("$ell", 80, bytes(60)),
                "arc": ("$arc", 81, bytes(25)),
                "polygon": (
                    "$pol", 82,
                    struct.pack("<I8iI", 4, 0, 0, 100, 0, 100, 100, 0, 0, 0),
                ),
            }[other_owner]
            body += drawing(
                shape_component(
                    shape,
                    record(72, struct.pack("<iI", 1, 0) + bytes(25), 3)
                    + content
                    + record(tag, payload, 3),
                    root=True,
                )
            )
        else:
            body += (
                drawing(textbox_component(b"", level=2, root=True))
                + record(72, bytes(16), 2)
                + content
            )
    bodies = [(1, "root"), (2, "reply")]
    if other_number == 3:
        bodies.append((3, "Drawing memo"))
    for number, text in bodies:
        if missing_body and number == 2:
            continue
        body += record(93, struct.pack("<I", number), 1)
        body += record(72, struct.pack("<H", 1) + bytes(14), 1)
        if recursive_body and number == 1:
            nested_number = 2 if nested_reply else 1
            body += paragraph(
                anchor("%%me", 3) + b"x\0" + end(nested_number) + b"\r\0", 1
            )
            body += field(9, nested_number, 2)
        else:
            body += paragraph(text + "\r", 1)
    extended = record(
        101,
        struct.pack("<IIIII", 2, 8, 7, 9, 7)
        if nested_reply
        else struct.pack("<III", 1, 8, 7),
    )
    if malformed_links:
        extended = extended[:-1]
    return make_hwp(
        tmp_path / "memo.hwp",
        body={0: body} if comment_section is None else {
            comment_section: body, 1 - comment_section: paragraph("Other section\r")
        },
        assets={"MemoExtended": raw_deflate(extended)},
    )


def test_native_comment_bodies_follow_memo_numbers_and_explicit_reply_ids(tmp_path):
    doc = openhanji.open(native_archive(tmp_path), strict=True)
    comments = list(doc.iter_comments())
    assert [(c["comment_id"], c.get("parent_id"), c["text"]) for c in comments] == [
        ("7", None, "root"),
        ("8", "7", "reply"),
    ]
    assert all(c["anchor_status"] == "resolved" for c in comments)
    assert doc.to_text() == "a"
    assert doc.to_markdown() == "a"
    jsonschema.validate(json.loads(doc.to_json(schema_version=2)), SCHEMA)


def test_missing_native_comment_body_is_never_substituted_with_another_memo(tmp_path):
    path = native_archive(tmp_path, missing_body=True)
    doc = openhanji.open(path)
    reply = next(c for c in doc.iter_comments() if c["comment_id"] == "8")
    assert reply["body_status"] == "missing"
    assert reply.get("text", "") == ""
    assert doc.to_text() == "a"
    with pytest.raises(openhanji.UnknownRecordError):
        openhanji.open(path, strict=True)


def test_truncated_native_reply_record_is_a_controlled_parser_error(tmp_path):
    with pytest.raises(openhanji.CorruptedFileError):
        openhanji.open(native_archive(tmp_path, malformed_links=True))


def test_orphan_native_memo_body_is_retained_with_an_explicit_diagnostic(tmp_path):
    import struct
    import zlib

    import olefile

    from tests.helpers.hwp_fixtures import paragraph, raw_deflate, record, write_ole

    path = native_archive(tmp_path)
    with olefile.OleFileIO(str(path)) as source:
        streams = {
            "/".join(name): source.openstream(name).read() for name in source.listdir()
        }
    body = zlib.decompress(streams["BodyText/Section0"], -15)
    body += record(93, struct.pack("<I", 99), 1)
    body += record(72, struct.pack("<H", 1) + bytes(14), 1)
    body += paragraph("unanchored comment\r", 1)
    streams["BodyText/Section0"] = raw_deflate(body)
    write_ole(path, streams)
    doc = openhanji.open(path)
    annotation = next(
        a
        for a in doc.sections[0].annotations
        if a.get("element_type") == "orphan_memo_body"
    )
    assert annotation["memo_number"] == 99
    assert any(r["tag"] == 67 for r in annotation["records"])
    assert "unanchored comment" not in doc.to_text()
    assert doc.report.status == "partial"
    with pytest.raises(openhanji.UnknownRecordError):
        openhanji.open(path, strict=True)


def test_comment_relationship_limits_check_cancellation():
    from openhanji.parsers.comments import resolve_threads

    calls = 0

    def checkpoint():
        nonlocal calls
        calls += 1
        if calls == 4:
            raise openhanji.ExtractionCancelledError("cancelled")

    comments = [
        {"comment_id": str(n), "source": "section", "source_ref": str(n)}
        for n in range(100)
    ]
    with pytest.raises(openhanji.ExtractionCancelledError):
        resolve_threads(comments, [], checkpoint, 128)
    assert calls == 4


@pytest.mark.parametrize("comment_section", [0, 1])
@pytest.mark.parametrize("extension", ["hwp", "hwpx"])
def test_unrelated_sections_do_not_invalidate_resolved_reply_links(
    tmp_path, comment_section, extension,
):
    if extension == "hwp":
        source = native_archive(tmp_path, comment_section=comment_section).read_bytes()
    else:
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as output:
            for index in range(2):
                fields = (
                    memo("7", "root") + memo("8", "reply")
                    if index == comment_section
                    else "<p/>"
                )
                output.writestr(f"Contents/section{index}.xml", f"<sec>{fields}</sec>")
            output.writestr(
                "Contents/memoExtended.xml",
                '<memosEx><memo id="8" parentId="7"/></memosEx>',
            )
        source = data.getvalue()
    for sections, count in (
        (None, 2), ((comment_section,), 2), ((1 - comment_section,), 0),
    ):
        doc = openhanji.open(
            source, options=openhanji.ParseOptions(strict=True, sections=sections)
        )
        comments = list(doc.iter_comments())
        assert len(comments) == count
        if comments:
            assert [(c["comment_id"], c.get("parent_id")) for c in comments] == [
                ("7", None), ("8", "7")
            ]
        assert doc.report.status == "complete"


def test_unknown_extended_memo_structure_does_not_invent_root_comments():
    doc = openhanji.open(archive(memo("7"), "<unknown/>"))
    assert list(doc.iter_comments())[0]["thread_status"] == "unavailable"
    assert doc.to_text() == "anchor"
    with pytest.raises(openhanji.UnknownRecordError):
        openhanji.open(archive(memo("7"), "<unknown/>"), strict=True)


@pytest.mark.parametrize("kind", ["hwp", "hwpx"])
def test_owned_comments_survive_early_stream_close_without_source_mutation(
    tmp_path, kind
):
    data = (
        native_archive(tmp_path).read_bytes() if kind == "hwp" else archive(memo("7"))
    )
    source = io.BytesIO(data)
    source.seek(3)
    with openhanji.iter_sections(source) as stream:
        section = next(stream).section
        assert any(a.get("type") == "comment" for a in section.annotations)
    assert source.tell() == 3
    assert not source.closed
    assert source.getvalue() == data
    assert list(stream) == []


def test_retained_hwpx_comment_metadata_obeys_the_document_byte_budget():
    from openhanji import ParseOptions, ResourceLimits

    data = archive(memo("7", "x" * 1000))
    with pytest.raises(openhanji.NotSupportedError):
        openhanji.open(
            data, options=ParseOptions(limits=ResourceLimits(document_bytes=1500))
        )


def test_empty_unknown_memo_part_does_not_establish_root_comments():
    data = io.BytesIO(archive(memo("7")))
    with zipfile.ZipFile(data, "a") as output:
        output.writestr("Contents/memoExtended.xml", "<unknown/>")
    doc = openhanji.open(data.getvalue())
    assert next(doc.iter_comments())["thread_status"] == "unavailable"
    assert doc.report.status == "partial"
    with pytest.raises(openhanji.UnknownRecordError):
        openhanji.open(data.getvalue(), strict=True)


def test_duplicate_native_memo_numbers_do_not_claim_a_unique_body(tmp_path):
    doc = openhanji.open(native_archive(tmp_path, duplicate_number=True))
    comments = list(doc.iter_comments())
    assert [comment["body_status"] for comment in comments] == [
        "ambiguous",
        "ambiguous",
    ]
    assert all(comment.get("text", "") == "" for comment in comments)
    assert any(
        a.get("element_type") == "orphan_memo_body" for a in doc.sections[0].annotations
    )


def test_native_memo_body_cannot_recursively_own_itself(tmp_path):
    path = native_archive(tmp_path, recursive_body=True)
    doc = openhanji.open(path)
    assert doc.report.status == "partial"
    assert any(c["body_status"] == "ambiguous" for c in doc.iter_comments())
    jsonschema.validate(json.loads(doc.to_json(schema_version=2)), SCHEMA)
    with pytest.raises(openhanji.UnknownRecordError):
        openhanji.open(path, strict=True)


def test_nested_native_anchor_cannot_claim_section_body_or_reply_ownership(tmp_path):
    doc = openhanji.open(
        native_archive(tmp_path, recursive_body=True, nested_reply=True)
    )
    comments = {c["comment_id"]: c for c in doc.iter_comments()}
    assert comments["9"]["body_status"] == "ambiguous"
    assert comments["9"]["thread_status"] == "cross_owner"
    assert comments["9"].get("text", "") == ""
    assert comments["8"]["body_status"] == "resolved"
    assert comments["8"]["text"] == "reply"
    assert doc.report.status == "partial"


def native_cell_comments(tmp_path, *, cross_cell_reply=False, duplicate_number=False):
    import struct

    from tests.helpers.hwp_fixtures import (
        anchor,
        control,
        make_hwp,
        paragraph,
        raw_deflate,
        record,
        string,
        table,
    )

    cells = []
    for column, identifier in enumerate([7, 8]):
        number = 1 if duplicate_number else column + 1
        end = struct.pack("<H", 4) + b"em%\0" + bytes(4) + struct.pack("<IH", number, 4)
        content = paragraph(anchor("%%me", 3) + b"a\0" + end + b"\r\0", 2)
        content += record(
            71,
            control("%unk")
            + struct.pack("<IB", 0x8001, 0)
            + string(f"MEMO/65535/{number}/0/0/Writer/\\;;")
            + struct.pack("<II", identifier, number),
            3,
        )
        cells.append((column, 0, 1, 1, content))
    body = paragraph(anchor("tbl ") + b"\r\0") + table(cells, 1, 2)
    for number, text in [(1, "left memo"), (2, "right memo")]:
        body += record(93, struct.pack("<I", number), 1)
        body += record(72, struct.pack("<H", 1) + bytes(14), 1)
        body += paragraph(text + "\r", 1)
    assets = (
        {"MemoExtended": raw_deflate(record(101, struct.pack("<III", 1, 8, 7)))}
        if cross_cell_reply
        else {}
    )
    return make_hwp(tmp_path / "cell-comments.hwp", body={0: body}, assets=assets)


def test_native_table_comments_own_distinct_bodies_without_leaking_into_cells(tmp_path):
    doc = openhanji.open(native_cell_comments(tmp_path), strict=True)
    comments = list(doc.iter_comments())
    assert [(c["comment_id"], c["text"]) for c in comments] == [
        ("7", "left memo"),
        ("8", "right memo"),
    ]
    assert len({c["anchor_owner_ref"] for c in comments}) == 2
    assert all(c["body_status"] == c["anchor_status"] == "resolved" for c in comments)
    assert all(c["thread_status"] == "root" for c in comments)
    assert [cell.text for cell in doc.tables[0].rows[0].cells] == ["a", "a"]
    assert "memo" not in doc.to_text() and "memo" not in doc.to_markdown()
    jsonschema.validate(json.loads(doc.to_json(schema_version=2)), SCHEMA)


def test_native_comment_author_preserves_the_explicit_command_field(tmp_path):
    doc = openhanji.open(native_archive(tmp_path), strict=True)
    assert [c["author"] for c in doc.iter_comments()] == ["Writer", "Writer"]


def test_native_reply_cannot_cross_table_cell_owners(tmp_path):
    path = native_cell_comments(tmp_path, cross_cell_reply=True)
    doc = openhanji.open(path)
    reply = next(c for c in doc.iter_comments() if c["comment_id"] == "8")
    assert reply["thread_status"] == "cross_owner"
    assert reply["text"] == "right memo"
    assert "parent_ref" not in reply
    with pytest.raises(openhanji.UnknownRecordError):
        openhanji.open(path, strict=True)


def test_duplicate_native_cell_numbers_leave_bodies_unclaimed(tmp_path):
    path = native_cell_comments(tmp_path, duplicate_number=True)
    doc = openhanji.open(path)
    comments = list(doc.iter_comments())
    assert all(c["body_status"] == "ambiguous" for c in comments)
    assert all(c.get("text", "") == "" for c in comments)
    assert (
        sum(
            a.get("element_type") == "orphan_memo_body"
            for a in doc.sections[0].annotations
        )
        == 2
    )
    with pytest.raises(openhanji.UnknownRecordError):
        openhanji.open(path, strict=True)


@pytest.mark.parametrize(
    "owner", ["note", "caption", "textbox", "ellipse", "arc", "polygon"]
)
def test_native_duplicate_memo_numbers_in_other_parsed_owners_do_not_claim_bodies(
    tmp_path, owner
):
    doc = openhanji.open(native_archive(tmp_path, other_owner=owner))
    comments = {c["comment_id"]: c for c in doc.iter_comments()}
    assert comments["7"]["body_status"] == "ambiguous"
    assert comments["9"]["body_status"] == "ambiguous"
    assert comments["7"].get("text", "") == comments["9"].get("text", "") == ""
    assert comments["8"]["text"] == "reply"
    assert any(
        a.get("element_type") == "orphan_memo_body" for a in doc.sections[0].annotations
    )
    assert "root" not in doc.to_text() and "root" not in doc.to_markdown()
    jsonschema.validate(json.loads(doc.to_json(schema_version=2)), SCHEMA)


@pytest.mark.parametrize("owner", ["note", "ellipse", "arc", "polygon"])
def test_unparsed_native_control_does_not_compete_for_section_comment_bodies(
    tmp_path, owner
):
    doc = openhanji.open(
        native_archive(tmp_path, other_owner=owner, anchor_other=False)
    )
    comments = {c["comment_id"]: c for c in doc.iter_comments()}
    assert set(comments) == {"7", "8"}
    assert comments["7"]["body_status"] == "resolved"
    assert comments["7"]["text"] == "root"
    assert comments["8"]["text"] == "reply"
    assert any(
        (r.semantic or {}).get("type") == "unsupported_control"
        for v in doc.walk()
        for r in getattr(v.node, "runs", [])
    )


@pytest.mark.parametrize("owner", ["header", "footer"])
@pytest.mark.parametrize("anchored", [False, True])
def test_parsed_native_header_footer_memo_numbers_compete_even_without_anchor(
    tmp_path, owner, anchored
):
    path = native_archive(tmp_path, other_owner=owner, anchor_other=anchored)
    doc = openhanji.open(path)
    comments = {c["comment_id"]: c for c in doc.iter_comments()}
    assert set(comments) == {"7", "8", "9"}
    assert comments["7"]["body_status"] == comments["9"]["body_status"] == "ambiguous"
    assert comments["7"].get("text", "") == comments["9"].get("text", "") == ""
    assert comments["8"]["text"] == "reply"
    blocks = doc.sections[0].headers if owner == "header" else doc.sections[0].footers
    assert blocks and any(
        run.semantic and run.semantic.get("field_id") == "9"
        for node in blocks
        for run in getattr(node, "runs", [])
    )
    assert any(
        a.get("element_type") == "orphan_memo_body" for a in doc.sections[0].annotations
    )
    assert "root" not in doc.to_text() and "root" not in doc.to_markdown()
    before = doc.to_json(schema_version=2)
    jsonschema.validate(json.loads(before), SCHEMA)
    assert doc.to_json(schema_version=2) == before
    assert doc.report.status == "partial"
    with pytest.raises(openhanji.UnknownRecordError):
        openhanji.open(path, strict=True)


def test_native_comment_metadata_budget_applies_while_fields_are_created():
    from openhanji.document import Section
    from openhanji.parsers.hwp import FieldState, Node
    from openhanji.parsers.hwp_comments import NativeComments
    from openhanji.parsers.hwp_records import Record

    charged = 0

    def reserve(size):
        nonlocal charged
        charged += size
        if charged > 1000:
            raise openhanji.NotSupportedError("comment metadata byte limit")

    comments = NativeComments(
        lambda: None, lambda *args: None, reserve, lambda node: [], 128
    )
    section = Section(source_path="BodyText/Section0")
    with pytest.raises(
        openhanji.NotSupportedError, match="comment metadata byte limit"
    ):
        for identifier in range(100):
            state = FieldState(
                {
                    "field_type": "MEMO",
                    "memo_number": identifier,
                    "field_id": str(identifier),
                }
            )
            node = Node(Record(71, 0, b"", identifier, section.source_path))
            comments.run(state, node, section, lambda *args: [])
    assert len(comments.annotations) < 100


def test_native_comment_final_metadata_adjusts_existing_reservation_exactly():
    from openhanji.document import Section
    from openhanji.parsers.hwp import FieldState, Node
    from openhanji.parsers.hwp_comments import NativeComments
    from openhanji.parsers.hwp_records import Record

    charged = []
    comments = NativeComments(
        lambda: None, lambda *args: None, charged.append, lambda node: [], 128
    )
    section = Section(source_path="BodyText/Section0")
    state = FieldState({"field_type": "MEMO", "memo_number": 1, "field_id": "7"})
    comments.run(
        state,
        Node(Record(71, 0, b"", 0, section.source_path)),
        section,
        lambda *args: [],
    )
    state.comment.update(
        anchor_status="resolved",
        anchor_end_source=section.source_path,
        anchor_end_ref="end",
    )
    comments.finish(section, [])
    assert sum(charged) == len(json.dumps(section.annotations[0]).encode("utf-8"))


def test_native_comment_budget_failure_closes_archives_preserves_input_and_allows_reuse(
    tmp_path, monkeypatch
):
    from openhanji.parsers import hwp

    path = native_archive(tmp_path)
    original = path.read_bytes()
    archives = []
    open_archive = hwp.olefile.OleFileIO
    error = openhanji.NotSupportedError("comment metadata byte limit")

    def capture(*args, **kwargs):
        archive = open_archive(*args, **kwargs)
        archives.append(archive)
        return archive

    def reject(self, size):
        raise error

    monkeypatch.setattr(hwp.olefile, "OleFileIO", capture)
    parser = hwp.HwpParser()
    source = io.BytesIO(original)
    source.seek(3)
    with monkeypatch.context() as local:
        local.setattr(hwp.Context, "reserve_comment_metadata", reject)
        with pytest.raises(openhanji.NotSupportedError) as caught:
            parser.parse(path)
        assert caught.value is error
        with pytest.raises(openhanji.NotSupportedError) as borrowed:
            openhanji.open(source)
        assert borrowed.value is error
    assert source.tell() == 3 and not source.closed and source.getvalue() == original
    assert [c["text"] for c in parser.parse(path).iter_comments()] == ["root", "reply"]
    assert [c["text"] for c in openhanji.open(source).iter_comments()] == [
        "root",
        "reply",
    ]
    assert archives and all(
        archive.fp is None or archive.fp.closed for archive in archives
    )
    assert path.read_bytes() == original


@pytest.mark.parametrize("order", ["forward", "reverse", "interleaved"])
def test_reply_depth_limit_is_independent_of_stored_comment_order(order):
    identifiers = list(range(1, 17))
    if order == "reverse":
        identifiers.reverse()
    elif order == "interleaved":
        identifiers = identifiers[::2] + identifiers[1::2]
    data = archive(
        "".join(memo(str(n), f"body-{n}") for n in identifiers),
        "".join(f'<memo id="{n}" parentId="{n - 1}"/>' for n in range(2, 17)),
    )
    doc = openhanji.open(
        data, options=openhanji.ParseOptions(limits=openhanji.ResourceLimits(depth=12))
    )
    comments = {int(c["comment_id"]): c for c in doc.iter_comments()}
    assert comments[1]["thread_status"] == "root"
    assert all(comments[n]["thread_status"] == "resolved" for n in range(2, 14))
    assert all(comments[n]["thread_status"] == "depth_limit" for n in range(14, 17))
    assert all("parent_ref" not in comments[n] for n in range(14, 17))
    before = doc.to_json(schema_version=2)
    jsonschema.validate(json.loads(before), SCHEMA)
    assert doc.to_text() == "\n".join("anchor" for _ in identifiers)
    assert doc.to_markdown() == "\n\n".join("anchor" for _ in identifiers)
    assert doc.to_json(schema_version=2) == before
    with pytest.raises(openhanji.UnknownRecordError):
        openhanji.open(
            data,
            options=openhanji.ParseOptions(
                strict=True, limits=openhanji.ResourceLimits(depth=12)
            ),
        )


def test_thread_graph_failures_and_depth_are_order_independent():
    from itertools import permutations, product

    from openhanji.parsers.comments import resolve_threads

    for targets in product((None, 1, 2, 3, 99), repeat=3):
        expected = {}
        for identifier in (1, 2, 3):
            path = set()
            cursor = identifier
            while cursor in (1, 2, 3) and targets[cursor - 1] is not None:
                if cursor in path:
                    status = "cyclic"
                    break
                path.add(cursor)
                cursor = targets[cursor - 1]
            else:
                status = (
                    "missing"
                    if cursor == 99
                    else (
                        "root"
                        if not path
                        else "resolved"
                        if len(path) <= 1
                        else "depth_limit"
                    )
                )
            expected[str(identifier)] = status
        for order in permutations((1, 2, 3)):
            comments = [
                {"comment_id": str(n), "source": "section", "source_ref": str(n)}
                for n in order
            ]
            links = [
                {
                    "id": str(n),
                    "parent_id": str(target),
                    "source": "memo",
                    "source_ref": str(n),
                }
                for n, target in enumerate(targets, 1)
                if target is not None
            ]
            resolve_threads(comments, links, lambda: None, 1)
            assert {c["comment_id"]: c["thread_status"] for c in comments} == expected
            assert all(
                "parent_ref" not in c
                for c in comments
                if c["thread_status"] != "resolved"
            )


@pytest.mark.parametrize("reverse", [False, True])
def test_native_reply_chain_obeys_depth_limit_without_losing_bodies(tmp_path, reverse):
    import struct

    from openhanji.options import ResourceLimits
    from tests.helpers.hwp_fixtures import (
        anchor,
        control,
        make_hwp,
        paragraph,
        raw_deflate,
        record,
        string,
    )

    identifiers = list(range(1, 17))
    if reverse:
        identifiers.reverse()
    body = b""
    for n in identifiers:
        end = struct.pack("<H", 4) + b"em%\0" + bytes(4) + struct.pack("<IH", n, 4)
        body += paragraph(anchor("%%me", 3) + b"a\0" + end + b"\r\0")
        body += record(
            71,
            control("%unk")
            + struct.pack("<IB", 0x8001, 0)
            + string(f"MEMO/65535/{n}/0/0/Writer/\\;;")
            + struct.pack("<II", n, n),
            1,
        )
    for n in identifiers:
        body += record(93, struct.pack("<I", n), 1)
        body += record(72, struct.pack("<H", 1) + bytes(14), 1)
        body += paragraph(f"body-{n}\r", 1)
    extended = record(
        101,
        struct.pack("<I", 15)
        + b"".join(struct.pack("<II", n, n - 1) for n in range(2, 17)),
    )
    path = make_hwp(
        tmp_path / "comments.hwp",
        body={0: body},
        assets={"MemoExtended": raw_deflate(extended)},
    )
    doc = openhanji.open(
        path, options=openhanji.ParseOptions(limits=ResourceLimits(depth=12))
    )
    comments = {int(c["comment_id"]): c for c in doc.iter_comments()}
    assert len(comments) == 16
    assert comments[1]["thread_status"] == "root"
    assert all(comments[n]["thread_status"] == "resolved" for n in range(2, 14))
    assert all(comments[n]["thread_status"] == "depth_limit" for n in range(14, 17))
    assert all(comments[n]["text"] == f"body-{n}" for n in identifiers)
    before = doc.to_json(schema_version=2)
    jsonschema.validate(json.loads(before), SCHEMA)
    assert doc.to_text() == "\n".join("a" for _ in identifiers)
    assert not any(f"body-{n}" in doc.to_markdown() for n in identifiers)
    assert doc.to_json(schema_version=2) == before


@pytest.mark.parametrize("cyclic", [False, True])
def test_long_reply_graphs_remain_iterative_and_explicitly_bounded(cyclic):
    from openhanji.parsers.comments import resolve_threads

    size = 4096
    comments = [
        {"comment_id": str(n), "source": "section", "source_ref": str(n)}
        for n in reversed(range(size))
    ]
    links = [
        {"id": str(n), "parent_id": str(n - 1), "source": "memo", "source_ref": str(n)}
        for n in range(1, size)
    ]
    if cyclic:
        links.append(
            {"id": "0", "parent_id": str(size - 1), "source": "memo", "source_ref": "0"}
        )
    resolve_threads(comments, links, lambda: None, 12)
    for comment in comments:
        identifier = int(comment["comment_id"])
        expected = (
            "cyclic"
            if cyclic
            else (
                "root"
                if identifier == 0
                else "resolved"
                if identifier <= 12
                else "depth_limit"
            )
        )
        assert comment["thread_status"] == expected
        assert ("parent_ref" in comment) == (expected == "resolved")


@pytest.mark.parametrize("owner", ["textbox", "ellipse", "arc", "polygon"])
def test_native_drawing_comment_has_its_own_body_and_owner(tmp_path, owner):
    doc = openhanji.open(
        native_archive(tmp_path, other_owner=owner, other_number=3), strict=True
    )
    comments = {c["comment_id"]: c for c in doc.iter_comments()}
    assert comments["9"]["text"] == "Drawing memo"
    assert comments["9"]["body_status"] == "resolved"
    assert comments["9"]["anchor_status"] == "resolved"
    assert comments["9"]["anchor_owner_ref"] != comments["7"]["anchor_owner_ref"]
    assert comments["7"]["text"] == "root"
    assert comments["8"]["text"] == "reply"
    assert "Drawing memo" not in doc.to_text()
    assert "Drawing memo" not in doc.to_markdown()
    jsonschema.validate(json.loads(doc.to_json(schema_version=2)), SCHEMA)


def test_unmatched_memo_end_does_not_close_the_other_comment(tmp_path):
    doc = openhanji.open(native_archive(tmp_path, second_end=3))
    first, second = doc.iter_comments()
    assert first["anchor_status"] == "resolved"
    assert second["anchor_status"] == "missing"
    assert second["text"] == "reply"
    assert first["text"] == "root"
    assert second["body_status"] == "resolved"
    assert doc.report.status == "partial"
    assert any(
        d.code == "unsupported_content"
        and d.source == "BodyText/Section0, offset 0, tag 66"
        for d in doc.report.diagnostics
    )
