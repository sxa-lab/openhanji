import xml.etree.ElementTree as ET

import pytest

from openhanji.parsers.hwpx_numbering import NumberingIndex, NumberingState


def index(start=0):
    return NumberingIndex.from_header(
        ET.fromstring(
            '<head><numbering id="1" start="0">'
            '<paraHead level="1" start="1" numFormat="DIGIT">^1.</paraHead>'
            '<paraHead level="2" start="1" numFormat="HANGUL_SYLLABLE">^2.</paraHead>'
            '<paraHead level="3" start="1" numFormat="DIGIT">^3)</paraHead>'
            "</numbering>"
            f'<numbering id="2" start="{start}">'
            '<paraHead level="1" start="7" numFormat="DIGIT">^1.</paraHead>'
            '<paraHead level="2" start="1" numFormat="HANGUL_SYLLABLE">^2.</paraHead>'
            "</numbering>"
            '<paraPr id="10"><heading type="OUTLINE" level="0" idRef="0"/></paraPr>'
            '<paraPr id="11"><heading type="OUTLINE" level="1" idRef="0"/></paraPr>'
            '<paraPr id="12"><heading type="NUMBER" level="0" idRef="1"/></paraPr>'
            '<paraPr id="13"><heading type="NUMBER" level="2" idRef="1"/></paraPr>'
            '<paraPr id="14"><heading type="NUMBER" level="1" idRef="1"/></paraPr>'
            '<paraPr id="15"><heading type="NUMBER" level="0" idRef="2"/></paraPr>'
            "</head>"
        ),
        lambda: None,
    )


def annotations(state, shapes, outline="1", **kwargs):
    root = ET.fromstring(
        '<sec><p><run><secPr outlineShapeIDRef="' + outline + '"/>'
        "</run></p>"
        + "".join(f'<p paraPrIDRef="{s}"><run><t>{s}</t></run></p>' for s in shapes)
        + "</sec>"
    )
    locations = {id(p): f"/sec/p[{i}]" for i, p in enumerate(root)}
    return state.section(
        root, "Contents/section0.xml", locations, lambda: None, **kwargs
    )


def test_definition_counters_skipped_levels_and_section_outline_continuation():
    state = NumberingState(index())
    assert [
        a["label"] for a in annotations(state, ["10", "11", "12", "13", "14", "12"])
    ] == [
        "1.",
        "가.",
        "1.",
        "1)",
        "나.",
        "2.",
    ]
    assert [
        a["label"] for a in annotations(state, ["11", "10", "12"], outline="2")
    ] == [
        "나.",
        "2.",
        "3.",
    ]


def test_positive_outline_start_restarts_and_level_start_overrides_global():
    state = NumberingState(index(start=9))
    annotations(state, ["10"])
    assert annotations(state, ["10"], outline="2")[0]["label"] == "7."
    assert annotations(state, ["15"])[0]["label"] == "7."


def test_empty_table_parent_counts_before_cells():
    state = NumberingState(index())
    root = ET.fromstring(
        '<sec><p paraPrIDRef="12"><run><tbl><tr><tc><subList>'
        '<p paraPrIDRef="12"><run><t>cell</t></run></p>'
        "</subList></tc></tr></tbl></run></p>"
        '<p paraPrIDRef="12"/></sec>'
    )
    result = state.section(root, "s", {}, lambda: None)
    assert [a["label"] for a in result] == ["1.", "2.", "3."]
    assert all(a["label_basis"] == "source" for a in result)


@pytest.mark.parametrize("kind", ["rect", "ellipse", "arc", "polygon"])
@pytest.mark.parametrize("mode", ["exclusive", "shared", "misplaced"])
def test_drawing_numbering_keeps_other_owners_and_unverified_paths_separate(
    kind, mode
):
    content = (
        '<subList><p paraPrIDRef="12"><run><t>First drawing item.</t></run></p>'
        '<p paraPrIDRef="12"><run><t>Second drawing item.</t></run></p></subList>'
    )
    if mode != "misplaced":
        content = "<drawText>" + content + "</drawText>"
    body = '<p paraPrIDRef="12"/>' if mode == "shared" else ""
    root = ET.fromstring(
        f"<sec>{body}<p><run><{kind}>{content}</{kind}></run></p>"
        '<p paraPrIDRef="15"/></sec>'
    )
    locations = {id(e): str(i) for i, e in enumerate(root.iter())}
    result = NumberingState(index()).section(root, "s", locations, lambda: None)
    assert result[-1]["label"] == "7."
    if mode == "exclusive":
        assert [item["label"] for item in result] == ["1.", "2.", "7."]
    else:
        assert all("label" not in item for item in result[:-1])
        assert all(item["status"] != "resolved" for item in result[:-1])


@pytest.mark.parametrize("change", ["duplicate", "invalid_start", "unknown_format"])
def test_invalid_definitions_never_choose_or_guess(change):
    raw = (
        '<numbering id="1"><paraHead level="1" start="1" '
        'numFormat="DIGIT">^1.</paraHead></numbering>'
    )
    if change == "duplicate":
        raw += raw
    elif change == "invalid_start":
        raw = raw.replace('start="1"', 'start="' + "9" * 5000 + '"')
    else:
        raw = raw.replace("DIGIT", "UNOBSERVED")
    idx = NumberingIndex.from_header(
        ET.fromstring(
            "<head>" + raw + '<paraPr id="12"><heading type="NUMBER" level="0" '
            'idRef="1"/></paraPr></head>'
        ),
        lambda: None,
    )
    result = annotations(NumberingState(idx), ["12"])
    assert "label" not in result[0]
    assert result[0]["status"] != "resolved"


def test_selected_section_context_is_explicit():
    result = annotations(NumberingState(index()), ["12"], context_complete=False)
    assert result[0]["status"] == "missing_context"
    assert "label" not in result[0]


def test_revision_or_unverified_owner_does_not_claim_display_labels():
    state = NumberingState(index())
    root = ET.fromstring(
        '<sec><p paraPrIDRef="12"><run><t><deleteBegin/>old'
        '<deleteEnd/></t></run></p><p paraPrIDRef="12"/></sec>'
    )
    result = state.section(root, "s", {}, lambda: None)
    assert [a["status"] for a in result] == ["revision_context", "revision_context"]
    root = ET.fromstring(
        '<sec><p><run><header><subList><p paraPrIDRef="12"/>'
        '</subList></header></run></p><p paraPrIDRef="12"/></sec>'
    )
    result = NumberingState(index()).section(root, "s", {}, lambda: None)
    assert [a["status"] for a in result] == ["unsupported_owner", "missing_context"]


def test_checkpoint_error_identity_is_preserved():
    error = RuntimeError("cancel")

    def stop():
        raise error

    with pytest.raises(RuntimeError) as exc:
        NumberingIndex.from_header(ET.fromstring("<head/>"), stop)
    assert exc.value is error


def test_parser_annotations_schema_exports_selection_and_reuse(tmp_path):
    import json
    import zipfile

    import jsonschema

    from openhanji.parsers.hwpx import HwpxParser
    from tests.unit.test_rich_document import SCHEMA

    path = tmp_path / "numbered.hwpx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "Contents/header.xml",
            '<head><numbering id="1" start="0"><paraHead level="1" start="1" '
            'numFormat="DIGIT">^1.</paraHead></numbering><paraPr id="1">'
            '<heading type="NUMBER" idRef="1" level="0"/></paraPr></head>',
        )
        for i in range(2):
            archive.writestr(
                f"Contents/section{i}.xml",
                f'<sec><p paraPrIDRef="1"><run><t>item {i}</t></run></p></sec>',
            )
    parser = HwpxParser()
    doc = parser.parse(path)
    assert [s.annotations[0]["label"] for s in doc.sections] == ["1.", "2."]
    assert doc.to_text() == "item 0\nitem 1"
    assert doc.to_markdown() == "1. item 0\n\n1. item 1"
    data = json.loads(doc.to_json(schema_version=2))
    jsonschema.validate(data, SCHEMA)
    assert data["sections"][1]["annotations"][0]["label"] == "2."
    selected = list(parser.iter_sections(path, section_indices=frozenset({1})))
    assert selected[0].annotations[0]["status"] == "missing_context"
    assert parser.parse(path).sections[0].annotations[0]["label"] == "1."


def test_duplicate_shapes_and_invalid_templates_are_unresolved():
    idx = index()
    idx.shapes["12"] = None
    result = annotations(NumberingState(idx), ["12", "15"])
    assert [a["status"] for a in result] == ["unresolved_shape", "missing_context"]
    idx = index()
    idx.definitions["1"][0].text = "^bad ^1."
    result = annotations(NumberingState(idx), ["12"])
    assert result[0]["status"] == "unsupported_format"
    assert "label" not in result[0]


def test_metadata_reservation_stops_before_accumulation():
    error = RuntimeError("metadata budget")

    def reserve(item):
        raise error

    with pytest.raises(RuntimeError) as exc:
        annotations(NumberingState(index()), ["12", "12"], reserve=reserve)
    assert exc.value is error


def test_label_unit_limit_and_cancellation_inside_placeholder_expansion():
    from openhanji.exceptions import NotSupportedError

    idx = index()
    idx.definitions["1"][0].text = "^1" * 100
    with pytest.raises(NotSupportedError, match="label text unit limit"):
        annotations(NumberingState(idx, max_text_units=10), ["12"])
    calls = 0
    error = RuntimeError("cancel expansion")

    def checkpoint():
        nonlocal calls
        calls += 1
        if calls == 3:
            raise error

    with pytest.raises(RuntimeError) as exc:
        annotations(NumberingState(idx, checkpoint), ["12"])
    assert exc.value is error
    assert calls == 3


def test_parser_metadata_budget_failure_does_not_contaminate_reuse(tmp_path):
    import zipfile

    from openhanji.exceptions import NotSupportedError
    from openhanji.parsers.hwpx import HwpxParser

    header = (
        '<head><numbering id="1"><paraHead level="1" start="1" '
        'numFormat="DIGIT">^1.</paraHead></numbering><paraPr id="1">'
        '<heading type="NUMBER" idRef="1" level="0"/></paraPr></head>'
    )
    section = "<sec>" + '<p paraPrIDRef="1"><run><t>x</t></run></p>' * 10 + "</sec>"
    path = tmp_path / "budget.hwpx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("Contents/header.xml", header)
        archive.writestr("Contents/section0.xml", section)
    parser = HwpxParser()
    parser.max_document_bytes = len(header) + len(section) + 1
    with pytest.raises(NotSupportedError, match="numbering metadata byte limit"):
        parser.parse(path)
    assert parser._metadata_expansion_bytes == 0
    parser.max_document_bytes = 10000
    assert parser.parse(path).sections[0].annotations[0]["label"] == "1."


@pytest.mark.parametrize(
    "owner", ["header", "footNote", "endNote", "drawText", "unknown"]
)
def test_parser_source_walk_keeps_owned_numbering_out_of_body_counters(tmp_path, owner):
    import zipfile

    from openhanji.parsers.hwpx import HwpxParser

    path = tmp_path / "owners.hwpx"
    header = (
        '<head><numbering id="1"><paraHead level="1" start="1" '
        'numFormat="DIGIT">^1.</paraHead></numbering><paraPr id="1">'
        '<heading type="NUMBER" idRef="1" level="0"/></paraPr></head>'
    )
    section = (
        f'<sec><p><run><ctrl><{owner}><subList><p paraPrIDRef="1">'
        f"<run><t>owned</t></run></p></subList></{owner}></ctrl></run></p>"
        '<p paraPrIDRef="1"><run><t>body</t></run></p></sec>'
    )
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("Contents/header.xml", header)
        archive.writestr("Contents/section0.xml", section)
    items = [
        a
        for a in HwpxParser().parse(path).sections[0].annotations
        if a["type"] == "numbering"
    ]
    assert [a["status"] for a in items] == ["unsupported_owner", "missing_context"]
    assert all("label" not in a for a in items)


@pytest.mark.parametrize("kind", ["footNote", "endNote"])
@pytest.mark.parametrize("preindexed", [False, True])
def test_note_list_uses_its_exclusive_definition(kind, preindexed):
    root = ET.fromstring(
        f"<sec><p><run><ctrl><{kind}><subList>"
        '<p paraPrIDRef="12"><run><t>Check the extraction report.</t></run></p>'
        '<p paraPrIDRef="12"><run><t>Retain the original document.</t></run></p>'
        f'</subList></{kind}></ctrl></run></p><p paraPrIDRef="15"/></sec>'
    )
    options = {}
    if preindexed:
        paragraphs = list(root.iter("p"))
        note_paragraphs = list(root.find(f"./p/run/ctrl/{kind}/subList"))
        options = {
            "paragraphs": [(p, True) for p in paragraphs],
            "paragraph_owners": {
                id(p): "note:/note" if p in note_paragraphs else "body"
                for p in paragraphs
            },
        }
    result = NumberingState(index()).section(root, "s", {}, lambda: None, **options)
    assert [a["label"] for a in result] == ["1.", "2.", "7."]
    assert all(a["status"] == "resolved" for a in result)


@pytest.mark.parametrize("kind", ["footNote", "endNote"])
def test_body_definition_is_not_reused_for_a_note_in_another_section(kind):
    state = NumberingState(index())
    assert annotations(state, ["12"])[0]["label"] == "1."
    root = ET.fromstring(
        f'<sec><p><run><ctrl><{kind}><subList><p paraPrIDRef="12">'
        f"<run><t>Note text.</t></run></p></subList></{kind}></ctrl></run></p></sec>"
    )
    result = state.section(root, "next", {}, lambda: None)
    assert result[0]["status"] == "unsupported_owner"
    assert "label" not in result[0]
    assert annotations(state, ["12"])[0]["status"] == "missing_context"


def test_extended_heading_uses_the_explicit_supported_namespace_case():
    root = ET.fromstring(
        """<head xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph">
    <paraPr id="3"><hp:switch><hp:case hp:required-namespace="http://www.hancom.co.kr/hwpml/2016/paragraph">
    <heading type="NUMBER" idRef="2" level="9"/></hp:case><hp:default>
    <heading type="NONE" idRef="0" level="0"/></hp:default></hp:switch></paraPr></head>
    """
    )
    heading = NumberingIndex.from_header(root, lambda: None).shapes["3"]
    assert heading is not None
    assert heading.get("level") == "9"
    assert heading.get("type") == "NUMBER"
