import io
import json
import zipfile

import jsonschema
import pytest

import openhanji
from openhanji.exceptions import UnknownRecordError
from openhanji.options import ParseOptions
from tests.unit.test_rich_document import SCHEMA

HEADER = (
    '<head><trackChanges><trackChange id="1" type="Insert" authorID="2" '
    'date="2026-01-01T00:00:00Z" hide="0"/></trackChanges>'
    '<trackChangeAuthors><trackChangeAuthor id="2" name="Writer" mark="1"/>'
    "</trackChangeAuthors></head>"
)
BODY = (
    '<sec><p><run><t>base<insertBegin Id="7" TcId="01"/>new'
    '<insertEnd Id="7" TcId="1"/></t></run></p></sec>'
)


def load(header=HEADER, body=BODY, *, strict=False, sections=None):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("Contents/header.xml", header)
        archive.writestr("Contents/section0.xml", body)
        archive.writestr(
            "Contents/section1.xml", "<sec><p><run><t>last</t></run></p></sec>"
        )
    return openhanji.open(
        data.getvalue(), options=ParseOptions(strict=strict, sections=sections)
    )


def test_revision_and_author_sources_are_retained_once_and_linked_numerically():
    doc = load(strict=True)
    annotations = doc.sections[0].annotations
    changes = [a for a in annotations if a["element_type"] == "trackChange"]
    authors = [a for a in annotations if a["element_type"] == "trackChangeAuthor"]
    assert len(changes) == len(authors) == 1
    assert changes[0]["attributes"]["date"] == "2026-01-01T00:00:00Z"
    assert changes[0]["author_ref"] == authors[0]["source_ref"]
    assert changes[0]["source"] == authors[0]["source"] == "Contents/header.xml"
    assert authors[0]["attributes"]["name"] == "Writer"
    markers = [
        a for a in annotations if a["element_type"] in {"insertBegin", "insertEnd"}
    ]
    assert all(a["change_ref"] == changes[0]["source_ref"] for a in markers)
    assert not doc.sections[1].annotations
    assert doc.to_text(revision_view="original") == "base\nlast"
    source = doc.to_json(schema_version=2)
    jsonschema.validate(json.loads(source), SCHEMA)
    doc.to_text()
    assert doc.to_json(schema_version=2) == source


def test_selected_section_keeps_header_revision_context_without_excluded_body():
    doc = load(sections=(1,), strict=True)
    assert doc.to_text() == "last"
    assert {a["element_type"] for a in doc.sections[0].annotations} == {
        "trackChange",
        "trackChangeAuthor",
    }


@pytest.mark.parametrize("attribute,tag", [("charTcId", "run"), ("paraTcId", "p")])
def test_formatting_reference_is_preserved_without_applying_unknown_snapshot(
    attribute, tag
):
    change_type = (
        'type="ParaShape" parashapeID="4"'
        if tag == "p"
        else 'type="CharShape" charshapeID="4"'
    )
    header = HEADER.replace('type="Insert"', change_type)
    paragraph_attributes = f' {attribute}="1"' if tag == "p" else ""
    run_attributes = f' {attribute}="1"' if tag == "run" else ""
    body = (
        f"<sec><p{paragraph_attributes}><run{run_attributes}>"
        "<t>body</t></run></p></sec>"
    )
    doc = load(header, body)
    assert doc.report.status == "partial"
    assert doc.to_text() == doc.to_text(revision_view="original") == "body\nlast"
    annotation = next(
        a for a in doc.sections[0].annotations if a["element_type"] == tag
    )
    assert annotation["attributes"][attribute] == "1"
    assert annotation["change_ref"]
    assert "body" not in annotation["xml"]
    with pytest.raises(UnknownRecordError):
        load(header, body, strict=True)


@pytest.mark.parametrize("value", ["0", "000"])
def test_zero_formatting_reference_is_not_an_active_revision(value):
    doc = load(
        "<head/>",
        f'<sec><p paraTcId="{value}"><run charTcId="{value}">'
        "<t>body</t></run></p></sec>",
        strict=True,
    )
    assert doc.report.status == "complete"


def test_duplicate_change_identifier_does_not_choose_an_arbitrary_definition():
    header = HEADER.replace(
        "</trackChanges>",
        '<trackChange id="01" type="Insert" authorID="2"/></trackChanges>',
    )
    doc = load(header)
    marker = next(
        a for a in doc.sections[0].annotations if a["element_type"] == "insertBegin"
    )
    assert marker["change_status"] == "ambiguous"
    assert "change_ref" not in marker
    assert marker["change_candidate_count"] == 2
    assert doc.report.status == "partial"
    with pytest.raises(UnknownRecordError):
        load(header, strict=True)


def test_missing_author_is_explicit_and_source_record_survives():
    doc = load(HEADER.replace('id="2" name="Writer"', 'id="3" name="Writer"'))
    change = next(
        a for a in doc.sections[0].annotations if a["element_type"] == "trackChange"
    )
    assert change["author_status"] == "missing"
    assert "author_ref" not in change
    assert doc.report.status == "partial"


@pytest.mark.parametrize("value", ["invalid", "-1", "4294967296", "１", "9" * 5000])
def test_invalid_formatting_identifier_is_retained_without_integer_conversion_failure(
    value,
):
    doc = load(
        "<head/>", f'<sec><p><run charTcId="{value}"><t>body</t></run></p></sec>'
    )
    annotation = doc.sections[0].annotations[0]
    assert annotation["change_status"] == "invalid"
    assert annotation["attributes"]["charTcId"] == value
    assert doc.report.status == "partial"
    assert doc.to_text() == "body\nlast"


def test_duplicate_authors_keep_all_sources_without_repeating_candidate_lists():
    header = HEADER.replace(
        "</trackChangeAuthors>",
        '<trackChangeAuthor id="02" name="Other"/></trackChangeAuthors>',
    )
    doc = load(header)
    change = next(
        a for a in doc.sections[0].annotations if a["element_type"] == "trackChange"
    )
    assert change["author_status"] == "ambiguous"
    assert change["author_candidate_count"] == 2
    assert "author_ref" not in change
    assert (
        len(
            [
                a
                for a in doc.sections[0].annotations
                if a["element_type"] == "trackChangeAuthor"
            ]
        )
        == 2
    )
    assert doc.report.status == "partial"
    with pytest.raises(UnknownRecordError):
        load(header, strict=True)


def test_missing_change_definition_is_explicit_when_header_metadata_exists():
    doc = load(HEADER.replace('id="1" type="Insert"', 'id="3" type="Insert"'))
    marker = next(
        a for a in doc.sections[0].annotations if a["element_type"] == "insertBegin"
    )
    assert marker["change_status"] == "missing"
    assert "change_ref" not in marker
    assert doc.report.status == "partial"


def test_legacy_run_formatting_reference_is_not_silently_ignored():
    doc = load(HEADER, '<sec><p><run paraTcId="1"><t>body</t></run></p></sec>')
    annotation = next(
        a for a in doc.sections[0].annotations if a["element_type"] == "run"
    )
    assert annotation["change_status"] == "resolved"
    assert doc.report.status == "partial"


def test_conflicting_change_kind_disables_filtering_for_the_whole_paragraph():
    doc = load(HEADER.replace('type="Insert"', 'type="Delete"'))
    marker = next(
        a for a in doc.sections[0].annotations if a["element_type"] == "insertBegin"
    )
    assert marker["change_status"] == "conflicting"
    assert doc.to_text(revision_view="original") == "basenew\nlast"
    assert all(run.revision is None for run in doc.sections[0].blocks[0].runs)
    assert doc.report.status == "partial"
    with pytest.raises(UnknownRecordError):
        load(HEADER.replace('type="Insert"', 'type="Delete"'), strict=True)


@pytest.mark.parametrize(
    "kind,attribute,shape",
    [("CharShape", "charshapeID", "charPr"), ("ParaShape", "parashapeID", "paraPr")],
)
def test_formatting_changes_link_unique_retained_source_definitions(
    kind, attribute, shape
):
    header = HEADER.replace('type="Insert"', f'type="{kind}" {attribute}="04"')
    header = header.replace(
        "</head>",
        f'<refList><{shape} id="4"><margin value="7"/></{shape}></refList></head>',
    )
    doc = load(header, "<sec><p><run><t>body</t></run></p></sec>", strict=True)
    annotations = doc.sections[0].annotations
    change = next(a for a in annotations if a["element_type"] == "trackChange")
    definition = next(a for a in annotations if a["element_type"] == shape)
    assert change["formatting_status"] == "resolved"
    assert change["formatting_ref"] == definition["source_ref"]
    assert change["formatting_source"] == definition["source"] == "Contents/header.xml"
    assert definition["type"] == "revision_formatting"
    assert "margin" in definition["xml"]
    assert definition["attributes"]["id"] == "4"
    assert not doc.sections[1].annotations
    before = doc.to_json(schema_version=2)
    jsonschema.validate(json.loads(before), SCHEMA)
    assert doc.to_text() == doc.to_text(revision_view="original") == "body\nlast"
    assert doc.to_json(schema_version=2) == before


@pytest.mark.parametrize(
    "identifier,definitions,status",
    [
        ("no", '<charPr id="4"/>', "invalid"),
        ("4", '<charPr id="5"/>', "missing"),
        ("4", '<charPr id="4"/><charPr id="04"/>', "ambiguous"),
    ],
)
def test_unresolved_formatting_definitions_are_explicit(
    identifier, definitions, status
):
    header = HEADER.replace(
        'type="Insert"', f'type="CharShape" charshapeID="{identifier}"'
    )
    header = header.replace("</head>", f"<refList>{definitions}</refList></head>")
    body = "<sec><p><run><t>body</t></run></p></sec>"
    doc = load(header, body)
    change = next(
        a for a in doc.sections[0].annotations if a["element_type"] == "trackChange"
    )
    assert change["formatting_status"] == status
    assert "formatting_ref" not in change
    assert doc.report.status == "partial"
    if status == "ambiguous":
        assert change["formatting_candidate_count"] == 2
        assert (
            len(
                [
                    a
                    for a in doc.sections[0].annotations
                    if a["type"] == "revision_formatting"
                ]
            )
            == 2
        )
    with pytest.raises(UnknownRecordError):
        load(header, body, strict=True)


def test_shared_formatting_definition_is_retained_once_with_selected_context():
    header = HEADER.replace('type="Insert"', 'type="CharShape" charshapeID="0"')
    header = header.replace(
        "</trackChanges>",
        '<trackChange id="3" type="CharShape" charshapeID="00" '
        'authorID="2"/></trackChanges>',
    )
    header = header.replace(
        "</head>", '<refList><charPr id="0"/><charPr id="9"/></refList></head>'
    )
    doc = load(header, "<sec/>", sections=(1,), strict=True)
    definitions = [
        a for a in doc.sections[0].annotations if a["type"] == "revision_formatting"
    ]
    assert len(definitions) == 1
    assert definitions[0]["attributes"]["id"] == "0"
    changes = [
        a for a in doc.sections[0].annotations if a["element_type"] == "trackChange"
    ]
    assert all(a["formatting_ref"] == definitions[0]["source_ref"] for a in changes)


def test_revision_header_retention_honors_budget_and_cancellation():
    import xml.etree.ElementTree as ET

    from openhanji.exceptions import NotSupportedError
    from openhanji.parsers.hwpx_revision_metadata import RevisionMetadata

    root = ET.fromstring(HEADER)
    with pytest.raises(NotSupportedError, match="Revision header metadata byte limit"):
        RevisionMetadata.from_header(
            root, "header.xml", lambda: None, max_metadata_bytes=1
        )

    def cancelled():
        raise RuntimeError("cancelled")

    with pytest.raises(RuntimeError, match="cancelled"):
        RevisionMetadata.from_header(root, "header.xml", cancelled)


@pytest.mark.parametrize("property_name,marker", [("bold", "**"), ("italic", "_")])
def test_single_run_character_history_projects_the_stored_previous_shape(
    property_name, marker
):
    header = HEADER.replace(
        'type="Insert"', 'type="CharShape" charshapeID="0"'
    ).replace(
        "</head>",
        '<charPr id="0" height="1000"/><charPr id="1" height="1000">'
        f"<{property_name}/></charPr></head>",
    )
    body = (
        '<sec><p><run charPrIDRef="1" charTcId="1">'
        "<t>Stored document text</t></run></p></sec>"
    )
    doc = load(header, body, strict=True)
    before = doc.to_json(schema_version=2)
    assert doc.to_markdown().splitlines()[0] == marker + "Stored document text" + marker
    assert (
        doc.to_markdown(revision_view="original").splitlines()[0]
        == "Stored document text"
    )
    run = doc._revision_projection("original").paragraphs[0].runs[0]
    assert getattr(run, property_name) is False
    assert run.formatting["character_shape_id"] == "0"
    assert getattr(doc.paragraphs[0].runs[0], property_name) is True
    assert doc.to_json(schema_version=2) == before
    jsonschema.validate(json.loads(before), SCHEMA)


@pytest.mark.parametrize("property_name", ["bold", "italic"])
@pytest.mark.parametrize("paragraphs", [False, True])
@pytest.mark.parametrize("second_shape", ["1", "2"])
def test_shared_character_history_restores_text_runs_across_current_shapes(
    property_name, paragraphs, second_shape
):
    header = HEADER.replace(
        'type="Insert"', 'type="CharShape" charshapeID="0"'
    ).replace(
        "</head>",
        '<charPr id="0" height="1000"/><charPr id="1" height="1000">'
        f"<{property_name}/></charPr><charPr id=\"2\" height=\"1000\">"
        f"<{property_name}/></charPr></head>",
    )
    boundary = "</p><p>" if paragraphs else ""
    body = (
        '<sec><p><run charPrIDRef="1" charTcId="1"><t>First </t></run>'
        + boundary
        + f'<run charPrIDRef="{second_shape}" charTcId="1"><t>second</t></run>'
        + '<run charPrIDRef="0" charTcId="1"><t/></run></p></sec>'
    )
    doc = load(header, body, strict=True)
    before = doc.to_json(schema_version=2)
    original = doc._revision_projection("original")
    assert all(
        getattr(run, property_name) for p in doc.paragraphs[:-1] for run in p.runs
    )
    assert all(
        not getattr(run, property_name) for p in original.paragraphs for run in p.runs
    )
    assert all(
        run.font_size == 10.0 for p in original.paragraphs[:-1] for run in p.runs
    )
    assert doc.to_markdown(revision_view="original") == (
        ("First \n\nsecond" if paragraphs else "First second") + "\n\nlast"
    )
    assert doc.to_json(schema_version=2) == before
    jsonschema.validate(json.loads(before), SCHEMA)


def test_character_history_keeps_source_labels_across_text_elements():
    header = HEADER.replace(
        'type="Insert"', 'type="CharShape" charshapeID="0"'
    ).replace(
        "</head>",
        '<charPr id="0" height="1000"/><charPr id="1" height="1000">'
        '<italic/></charPr><numbering id="1" start="7">'
        '<paraHead level="1" start="7" numFormat="DIGIT">^1.</paraHead></numbering>'
        '<paraPr id="0"><heading type="NUMBER" idRef="1" level="0"/></paraPr></head>',
    )
    body = (
        '<sec><p paraPrIDRef="0"><run charPrIDRef="1" charTcId="1">'
        "<t>Before </t><t>after</t></run></p></sec>"
    )
    doc = load(header, body, strict=True)
    assert doc.to_text(numbering="source") == "7. Before after\nlast"
    assert doc.to_markdown(numbering="source", revision_view="original") == (
        "7. Before after\n\nlast"
    )


@pytest.mark.parametrize("variant", ["unchanged", "different_shape", "control"])
@pytest.mark.parametrize("first", [True, False])
def test_shared_character_history_retains_conflicting_or_controlled_runs(
    variant, first
):
    header = HEADER.replace(
        'type="Insert"', 'type="CharShape" charshapeID="0"'
    ).replace(
        "</head>",
        '<charPr id="0" height="1000"/><charPr id="1" height="1000">'
        '<italic/></charPr><charPr id="2" height="1200"><italic/></charPr></head>',
    )
    reference = {"unchanged": "0", "different_shape": "2", "control": "1"}[variant]
    control = "<ctrl/>" if variant == "control" else ""
    incompatible = (
        f'<run charPrIDRef="{reference}" charTcId="1"><t>Second </t>{control}</run>'
    )
    compatible = '<run charPrIDRef="1" charTcId="1"><t>First </t></run>'
    body = (
        "<sec><p>"
        + (incompatible + compatible if first else compatible + incompatible)
        + '<run charPrIDRef="1" charTcId="1"><t>third</t></run></p></sec>'
    )
    doc = load(header, body)
    assert doc.report.status == "partial"
    assert any(
        "character-formatting history '1' is unresolved" in diagnostic.message
        for diagnostic in doc.report.diagnostics
    )
    assert all(run.revision is None for run in doc.paragraphs[0].runs)
    assert doc.to_markdown(revision_view="original") == doc.to_markdown()
    assert doc.to_text() == (
        "Second First third\nlast" if first else "First Second third\nlast"
    )


@pytest.mark.parametrize("previous,alignment", [
    ("JUSTIFY", "CENTER"), ("JUSTIFY", "JUSTIFY"),
    ("DISTRIBUTE", "DISTRIBUTE_SPACE"), ("DISTRIBUTE_SPACE", "LEFT"),
])
def test_single_paragraph_history_uses_the_previous_definition(previous, alignment):
    header = HEADER.replace(
        'type="Insert"', 'type="ParaShape" parashapeID="0"'
    ).replace(
        "</head>",
        f'<paraPr id="0"><align horizontal="{previous}"/></paraPr>'
        f'<paraPr id="1"><align horizontal="{alignment}"/>'
        '<margin><next value="600" unit="HWPUNIT"/></margin></paraPr></head>',
    )
    body = (
        '<sec><p paraPrIDRef="1" paraTcId="1">'
        "<run><t>Stored paragraph</t></run></p></sec>"
    )
    doc = load(header, body, strict=True)
    before = doc.to_json(schema_version=2)
    assert doc.paragraphs[0].align == alignment
    original = doc._revision_projection("original").paragraphs[0]
    assert original.align == previous
    assert original.formatting["paragraph_shape_id"] == "0"
    assert doc.to_text(revision_view="original") == doc.to_text()
    assert doc.to_json(schema_version=2) == before
    jsonschema.validate(json.loads(before), SCHEMA)


@pytest.mark.parametrize(
    "variant", ["uniform", "different_shape", "unresolved", "numbering"]
)
@pytest.mark.parametrize("first", [True, False])
def test_shared_paragraph_history_requires_uniform_complete_snapshots(variant, first):
    header = HEADER.replace(
        'type="Insert"', 'type="ParaShape" parashapeID="0"'
    ).replace(
        "</head>",
        '<paraPr id="0"><align horizontal="JUSTIFY"/></paraPr>'
        '<paraPr id="1"><align horizontal="CENTER"/></paraPr>'
        '<paraPr id="2"><align horizontal="RIGHT"/></paraPr>'
        '<numbering id="1" start="1"><paraHead level="1" numFormat="DIGIT">'
        '^1.</paraHead></numbering><paraPr id="3"><align horizontal="CENTER"/>'
        '<heading type="NUMBER" idRef="1" level="0"/></paraPr></head>',
    )
    reference = {
        "uniform": "1",
        "different_shape": "2",
        "unresolved": "9",
        "numbering": "3",
    }[variant]
    first_reference = "3" if variant == "numbering" else "1"
    paragraphs = [
        f'<p paraPrIDRef="{first_reference}" paraTcId="1"><run><t>First</t></run></p>',
        f'<p paraPrIDRef="{reference}" paraTcId="1"><run><t>Second</t></run></p>',
    ]
    if not first:
        paragraphs.reverse()
    doc = load(
        header, "<sec>" + "".join(paragraphs) + "</sec>", strict=variant == "uniform"
    )
    before = doc.to_json(schema_version=2)
    original = doc._revision_projection("original")
    if variant == "uniform":
        assert [p.align for p in original.paragraphs[:2]] == ["JUSTIFY", "JUSTIFY"]
        assert all(
            p.formatting["paragraph_shape_id"] == "0" for p in original.paragraphs[:2]
        )
    else:
        assert doc.report.status == "partial"
        assert [p.align for p in original.paragraphs] == [
            p.align for p in doc.paragraphs
        ]
        assert [p.style for p in original.paragraphs] == [
            p.style for p in doc.paragraphs
        ]
        assert not any("formatting_revision" in a for a in doc.sections[0].annotations)
    assert doc.to_text(revision_view="original") == doc.to_text()
    assert doc.to_json(schema_version=2) == before
    jsonschema.validate(json.loads(before), SCHEMA)


def test_paragraph_history_does_not_project_across_numbering_definitions():
    header = HEADER.replace(
        'type="Insert"', 'type="ParaShape" parashapeID="0"'
    ).replace(
        "</head>",
        '<paraPr id="0"><align horizontal="JUSTIFY"/>'
        '<heading type="NUMBER" idRef="1" level="0"/></paraPr>'
        '<paraPr id="1"><align horizontal="CENTER"/>'
        '<heading type="NUMBER" idRef="2" level="0"/></paraPr></head>',
    )
    body = (
        '<sec><p paraPrIDRef="1" paraTcId="1">'
        "<run><t>Stored paragraph</t></run></p></sec>"
    )
    doc = load(header, body)
    original = doc._revision_projection("original").paragraphs[0]
    assert original.align == "CENTER"
    assert original.formatting["paragraph_shape_id"] == "1"
    assert doc.report.status == "partial"


def test_character_history_keeps_memo_body_and_text_changes_separate():
    header = HEADER.replace(
        "</trackChanges>",
        '<trackChange id="3" type="CharShape" charshapeID="0" authorID="2"/>'
        "</trackChanges>",
    ).replace(
        "</head>", '<charPr id="0"/><charPr id="1"><bold/></charPr></head>'
    )
    doc = load(
        header,
        '<sec><p><run charPrIDRef="1" charTcId="3">'
        '<ctrl><fieldBegin id="7" type="MEMO"><subList><p><run charPrIDRef="1">'
        "<t>Check title</t></run></p></subList></fieldBegin></ctrl><t>Title</t>"
        '<ctrl><fieldEnd beginIDRef="07"/></ctrl></run>'
        '<run charPrIDRef="1" charTcId="3"><t><insertBegin Id="2" TcId="1"/>'
        ' page<insertEnd Id="2" TcId="1"/></t></run></p></sec>',
        strict=True,
    )
    original = doc._revision_projection("original").paragraphs[0]
    assert original.text == "Title"
    assert not next(run for run in original.runs if run.text).bold
    assert original.runs[0].children[0].runs[0].bold
    assert doc.paragraphs[0].text == "Title page"
