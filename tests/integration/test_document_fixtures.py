import hashlib
import json
import re
from collections import Counter
from pathlib import Path

import pytest

import openhanji
from tests.unit.test_rich_document import VALIDATOR

FIXTURES = Path(__file__).parents[1] / "test_files" / "documents"
MANIFEST = json.loads((FIXTURES / "manifest.json").read_text(encoding="utf-8"))
COMMENT_CASES = MANIFEST["files"]


@pytest.mark.parametrize("extension", ["hwp", "hwpx"])
@pytest.mark.parametrize("stem,names,categories,values", [
    (
        "inventory-chart", ["January", "February", "March"],
        ["Reports", "Forms", "Policies", "Guides"],
        [["12", "4", "3", "2"], ["18", "6", "5", "4"], ["24", "8", "7", "6"]],
    ),
    (
        "inventory-transposed", ["Reports", "Forms", "Policies", "Guides"],
        ["January", "February", "March"],
        [["12", "18", "24"], ["4", "6", "8"], ["3", "5", "7"], ["2", "4", "6"]],
    ),
    (
        "chart-values", ["January", "February", "March"],
        ["Reports", "Forms", "Policies – retained records", "Guides"],
        [["0", "4", "3", "2"], ["18", "", "5", "4"], ["24", "8", "-7.5", "6"]],
    ),
])
def test_chart_series_preserve_source_orientation_and_values(
    extension, stem, names, categories, values
):
    path = FIXTURES / f"openhanji-{stem}.{extension}"
    source = path.read_bytes()
    doc = openhanji.open(source)
    (chart,) = [
        visit.node for visit in doc.walk() if isinstance(visit.node, openhanji.Chart)
    ]
    assert chart.data["supported"]
    assert chart.data["chart_type"] == "barChart"
    assert chart.data["title"] == "Example document inventory"
    assert [series["name"] for series in chart.data["series"]] == names
    for series, expected in zip(chart.data["series"], values):
        assert series["categories"] == {
            str(i): category for i, category in enumerate(categories)
        }
        assert series["values"] == {str(i): value for i, value in enumerate(expected)}
    for render in (doc.to_text, doc.to_markdown):
        assert chart.data["title"] in render()
    VALIDATOR.validate(json.loads(doc.to_json(schema_version=2)))
    assert path.read_bytes() == source


@pytest.mark.parametrize("extension", ["hwp", "hwpx"])
@pytest.mark.parametrize("stem,expected", [
    ("numbering", [
        ("Read an HWP or HWPX document.", "I."),
        ("Inspect its text and tables.", "1.1"),
        ("Check footnotes and endnotes.", "1.1.1."),
        ("Retain the original resources.", ""),
        ("Export JSON, Markdown or plain text.", "1.1"),
        ("Review extraction diagnostics.", "1.1.1."),
    ]),
    ("comments-and-drawings", [
        ("DRAWING_ANCHOR textbox body.", "7."),
        ("OpenHanji preserves document text and comment ownership.", "1."),
        ("OpenHanji preserves numbered paragraphs.", "2."),
        ("OpenHanji keeps text with its source drawing.", "7."),
        ("OpenHanji retains the list definition.", "8."),
        ("OpenHanji preserves document text and comment ownership.", "3."),
        ("OpenHanji retains numbered paragraphs.", "4."),
    ]),
    ("content", [
        ("Read documents into a typed model.", "1."),
        ("Export JSON, Markdown or plain text.", "2."),
        ("Schema 2 preserves owned nodes.", "가."),
        ("Resource references remain available.", "나."),
        ("Inspect the extraction report.", "3."),
        ("Open an HWP or HWPX document.", "1."),
        ("Read its text and tables.", "2."),
        ("Text remains in its original cell.", "1."),
        ("Cell ownership is preserved.", "2."),
        ("Notes remain attached to their owner.", "1."),
        ("Exports retain the document structure.", "2."),
        ("Check the extraction report.", "1."),
        ("Retain the original source document.", "2."),
        ("", "3."),
        ("", "4."),
    ]),
])
def test_source_numbering_preserves_labels_and_independent_owners(
    extension, stem, expected
):
    doc = openhanji.open(FIXTURES / f"openhanji-{stem}.{extension}")
    visits = {visit.node.source_ref: visit for visit in doc.walk()}
    labels = [
        item for section in doc.sections for item in section.annotations
        if item.get("type") == "numbering" and item.get("source_ref") in visits
    ]
    assert len(labels) == len(expected)
    assert all(item["status"] == "resolved" for item in labels)
    assert Counter(
        (visits[item["source_ref"]].node.text, item["label"]) for item in labels
    ) == Counter(expected)
    definitions = {}
    for item in labels:
        visit = visits[item["source_ref"]]
        if stem == "comments-and-drawings":
            assert visit.parent_id is not None
            parent = next(
                v.node for v in visits.values() if v.node_id == visit.parent_id
            )
            assert isinstance(parent, openhanji.Drawing)
        elif stem == "numbering":
            assert visit.parent_id is None
        definitions.setdefault(visit.parent_id, set()).add(item["definition_id"])
    if stem == "comments-and-drawings":
        assert len(definitions) == 4
        assert all(len(ids) == 1 for ids in definitions.values())
        assert len(set.union(*definitions.values())) == 4
    elif stem == "numbering":
        assert len({item["definition_id"] for item in labels[:3]}) == 1
        assert len({item["definition_id"] for item in labels[3:]}) == 1
        assert labels[0]["definition_id"] != labels[3]["definition_id"]
    output = doc.to_text(numbering="source")
    markdown = doc.to_markdown(numbering="source")
    for text, label in expected:
        if not text:
            continue
        prefix = label + " " if label else ""
        assert output.count(prefix + text) == 1
        assert markdown.count(prefix + text.replace("_", "\\_")) == 1


@pytest.mark.parametrize("extension", ["hwp", "hwpx"])
def test_content_preserves_nested_notes_captions_and_resources(extension):
    path = FIXTURES / f"openhanji-content.{extension}"
    source = path.read_bytes()
    doc = openhanji.open(source, with_images=True)
    before = doc.to_json(schema_version=2)
    VALIDATOR.validate(json.loads(before))
    visits = list(doc.walk())
    paragraphs = {
        visit.node.text: visit
        for visit in visits
        if isinstance(visit.node, openhanji.Paragraph)
    }
    tab = "\t" if extension == "hwp" else " "
    for text in (
        "한국어와 Unicode: 한글, café, café, 𠮷田, 😀.",
        f"Text before tab{tab}Text after tab.",
        "Text before a soft line break\nText after the soft line break.",
        "Stored symbols: Ω",
    ):
        assert paragraphs[text].parent_id is None
        assert text in doc.to_text()
    assert [
        (run.text, run.href)
        for run in paragraphs["Project documentation."].node.runs
        if run.text
    ] == [("Project documentation.", "https://github.com/sxa-lab/openhanji")]
    (bookmark,) = [
        item for item in doc.iter_fields()
        if item.get("name") == "OpenHanji symbols"
    ]
    assert bookmark["owner_id"] == paragraphs["Stored symbols: Ω"].node_id
    drawing_text = paragraphs["Drawing paragraphs retain their source owner."]
    assert drawing_text.parent_id == paragraphs[
        "Text inside this drawing belongs to OpenHanji."
    ].parent_id
    drawing = next(v.node for v in visits if v.node_id == drawing_text.parent_id)
    assert (drawing.width, drawing.height) == (35625, 9750)
    assert drawing.geometry["anchor"]["x"] == 8850
    assert drawing.geometry["anchor"]["y"] == 24525
    cell = paragraphs["Exports retain the document structure."]
    assert "/cells/" in cell.node_id
    (note,) = [run for run in cell.node.runs if run.semantic]
    assert note.semantic["type"] == "footnote"
    assert "Retain the original source document." in [
        child.text for child in note.children if isinstance(child, openhanji.Paragraph)
    ]
    (nested_table,) = [
        child for child in note.children if isinstance(child, openhanji.Table)
    ]
    assert [
        [cell.blocks[0].text for cell in row.cells] for row in nested_table.rows
    ] == [
        ["Input format", "Extracted content"],
        ["HWP and HWPX", "Text, tables and notes"],
    ]
    footnote = paragraphs["2) FOOTNOTE_ANCHOR footnote body."]
    endnote = paragraphs["1) ENDNOTE_ANCHOR endnote body."]
    assert footnote.parent_id == endnote.parent_id
    owner = next(visit.node for visit in visits if visit.node_id == footnote.parent_id)
    assert [run.semantic["type"] for run in owner.runs if run.semantic] == [
        "footnote",
        "endnote",
    ]
    images = list(doc.iter_images())
    assert len(images) == 3
    assert {hashlib.sha256(image.data).hexdigest() for image in images} == {
        "53c948ea104b4adf716024d214618645e584f5887d90f6c089e33b30828ba640"
    }
    (captioned,) = [image for image in images if image.caption]
    assert captioned.caption.splitlines()[0] == "그림 2 SxA Lab"
    (caption_table,) = [
        block
        for block in captioned.caption_blocks
        if isinstance(block, openhanji.Table)
    ]
    assert [cell.blocks[0].text for cell in caption_table.rows[0].cells] == [
        "HWP",
        "HWPX",
    ]
    table = next(visit.node for visit in visits if visit.node_id == cell.parent_id)
    assert [[block.text for block in cell.blocks] for cell in table.rows[0].cells] == [
        ["Text remains in its original cell.", "Cell ownership is preserved."],
        [
            "Notes remain attached to their owner.",
            "Exports retain the document structure.",
        ],
    ]
    for visit in paragraphs.values():
        if "/headers/" in visit.node_id or "/footers/" in visit.node_id:
            assert visit.parent_id is None
    for render in (doc.to_text, doc.to_markdown):
        output = render()
        for text in (
            "Retain the original source document.",
            "FOOTNOTE_ANCHOR footnote body.",
            "ENDNOTE_ANCHOR endnote body.",
        ):
            assert output.count(text) == 1
    assert doc.to_json(schema_version=2) == before
    assert path.read_bytes() == source


@pytest.mark.parametrize("extension", ["hwp", "hwpx"])
def test_drawing_geometry_preserves_vertices_and_axes(extension):
    doc = openhanji.open(FIXTURES / f"openhanji-comments-and-drawings.{extension}")
    rectangle = {
        "point0": {"x": 0, "y": 0},
        "point1": {"x": 8504, "y": 0},
        "point2": {"x": 8504, "y": 8504},
        "point3": {"x": 0, "y": 8504},
    }
    expected = [rectangle] * 3 + [
        {
            "center": {"x": 10125, "y": 4950},
            "axis1": {"x": 20250, "y": 4950},
            "axis2": {"x": 10125, "y": 0},
        },
        {
            "center": {"x": 0, "y": 0},
            "axis1": {"x": 0, "y": 7875},
            "axis2": {"x": 20250, "y": 0},
        },
        {
            "points": [
                {"x": 0, "y": 0},
                {"x": 20250, "y": 0},
                {"x": 18225, "y": 9900},
                {"x": 2025, "y": 9900},
                {"x": 0, "y": 0},
            ]
        },
    ]
    keys = (
        "point0",
        "point1",
        "point2",
        "point3",
        "center",
        "axis1",
        "axis2",
        "points",
    )
    actual = [
        {key: visit.node.geometry[key] for key in keys if key in visit.node.geometry}
        for visit in doc.walk()
        if isinstance(visit.node, openhanji.Drawing)
    ]
    assert Counter(json.dumps(item, sort_keys=True) for item in actual) == Counter(
        json.dumps(item, sort_keys=True) for item in expected
    )
    assert Counter(
        (
            visit.node.geometry["rotation"]["angle_degrees"],
            visit.node.geometry["rotation"]["center_x"],
            visit.node.geometry["rotation"]["center_y"],
        )
        for visit in doc.walk() if isinstance(visit.node, openhanji.Drawing)
    ) == Counter([
        (0, 4252, 4252),
        (0, 4252, 4252 if extension == "hwp" else 4783),
        (0, 0, 0),
        (0, 0, 0),
        (0, 4252, 4252),
        (0, 0, 0),
    ])


@pytest.mark.parametrize("extension", ["hwp", "hwpx"])
def test_drawing_sizes_preserve_distinct_stored_dimensions(extension):
    doc = openhanji.open(
        FIXTURES / "drawings" / f"openhanji-drawing-dimensions.{extension}"
    )
    (_, shape) = [
        visit.node for visit in doc.walk()
        if isinstance(visit.node, openhanji.Drawing)
    ]
    assert (shape.width, shape.height) == (14173, 5669)
    assert shape.geometry["unit"] == "hwpunit"
    assert shape.geometry["original_size"] == {"width": 15000, "height": 5250}
    assert shape.geometry["current_size"] == (
        {"width": 15000, "height": 5250} if extension == "hwp"
        else {"width": 0, "height": 0}
    )
    assert shape.geometry["center"] == {"x": 7500, "y": 2625}
    assert shape.geometry["axis1"] == {"x": 15000, "y": 2625}
    assert shape.geometry["axis2"] == {"x": 7500, "y": 0}


@pytest.mark.parametrize("name,property_name,expected", [
    ("color-changed.hwp", "color", ["#FF0000", None]),
    ("size-changed.hwp", "font_size", [12.0, 10.0]),
    ("size-changed.hwpx", "font_size", [12.0, 10.0]),
])
def test_character_properties_preserve_adjacent_run_boundaries(
    name, property_name, expected
):
    doc = openhanji.open(FIXTURES / "formatting" / f"openhanji-{name}")
    paragraph = doc.sections[0].blocks[0]
    runs = [run for run in paragraph.runs if run.text]
    assert [run.text for run in runs] == [
        "OpenHanji ", "reads HWP and HWPX documents."
    ]
    assert [getattr(run, property_name) for run in runs] == expected


@pytest.mark.parametrize("path,expected_font", [
    ("formatting/openhanji-style-history.hwp", "Malgun Gothic"),
    ("formatting/openhanji-style-history.hwpx", "Malgun Gothic"),
    ("revisions/openhanji-list-format-rejected.hwp", "malgun gothic"),
    ("revisions/openhanji-list-format-rejected.hwpx", "malgun gothic"),
])
def test_named_style_reference_preserves_resolved_font(path, expected_font):
    doc = openhanji.open(FIXTURES / path)
    first, second = doc.sections[0].blocks[:2]
    assert first.formatting["style_id"] == "1"
    assert second.formatting["style_id"] == "0"
    assert {run.font_face for run in first.runs if run.text} == {expected_font}
    assert all(run.revision is None for run in first.runs)


@pytest.mark.parametrize("name", [
    "endnote-numbering.hwp", "endnote-numbering.hwpx",
    "note-numbering-continuation.hwp", "note-numbering-continuation.hwpx",
    "note-numbering-restart.hwp", "numbering-start-five.hwpx",
])
def test_numbering_preserves_owner_counters_and_unresolved_context(name):
    doc = openhanji.open(FIXTURES / "numbering" / f"openhanji-{name}")
    visits = {visit.node.source_ref: visit for visit in doc.walk()}
    labels = [
        (visits[item["source_ref"]], item)
        for section in doc.sections for item in section.annotations
        if item.get("type") == "numbering" and item.get("source_ref") in visits
    ]
    if name.startswith("endnote-numbering"):
        (note,) = [
            run for visit in doc.walk()
            if isinstance(visit.node, openhanji.Paragraph)
            for run in visit.node.runs
            if run.semantic and run.semantic["type"] == "endnote"
        ]
        assert [child.text for child in note.children] == [
            "Check the extraction report.", "Retain the original source document."
        ]
        assert [(visit.node.text, item["label"]) for visit, item in labels] == [
            ("Check the extraction report.", "1."),
            ("Retain the original source document.", "2."),
        ]
    elif name.startswith("note-numbering-continuation"):
        unresolved = {
            visit.node.text: item for visit, item in labels
            if item["status"] != "resolved"
        }
        assert {text: item["status"] for text, item in unresolved.items()} == {
            "Notes remain attached to their owner.": "unresolved_definition",
            "Exports retain the document structure.": "missing_context",
            "Check the extraction report.": "unsupported_owner",
            "Retain the original source document.": "unsupported_owner",
        }
        assert all(item.get("label") is None for item in unresolved.values())
        output = doc.to_text(numbering="source")
        assert all(output.count(text) == 1 for text in unresolved)
    elif name.startswith("note-numbering-restart"):
        (restarted,) = [
            item for visit, item in labels
            if visit.node.text == "Read documents into a typed model."
            and "/runs/" in visit.node_id
        ]
        continued = [
            item for visit, item in labels
            if visit.node.text in (
                "Check the extraction report.", "Retain the original source document."
            ) or not visit.node.text
        ]
        assert [item["label"] for item in continued] == ["1.", "2.", "3."]
        assert len({item["definition_id"] for item in continued}) == 1
        assert restarted["definition_id"] != continued[0]["definition_id"]
        assert restarted["label"] == "1."
    else:
        assert [item["label"] for _, item in labels] == [
            "5.", "6.", "7.", "8.", "9.", "10."
        ]
        output = doc.to_text(numbering="source")
        assert "5. Read an HWP or HWPX document." in output
        assert "10. Review extraction diagnostics." in output
    if not name.startswith("note-numbering-continuation"):
        assert all(item["status"] == "resolved" for _, item in labels)
    VALIDATOR.validate(json.loads(doc.to_json(schema_version=2)))


@pytest.mark.parametrize("extension", ["hwp", "hwpx"])
def test_comments_preserve_each_author_and_content_owner(extension):
    path = FIXTURES / f"openhanji-comments-and-drawings.{extension}"
    source = path.read_bytes()
    doc = openhanji.open(source)
    assert doc.metadata.author == "OpenHanji"
    assert doc.metadata.subject == "Copyright property of OpenHanji"
    before = doc.to_json(schema_version=2)
    VALIDATOR.validate(json.loads(before))
    visits = {visit.node_id: visit for visit in doc.walk()}
    fields = {
        item["field_id"]: item
        for item in doc.iter_fields()
        if item.get("field_type") == "MEMO"
    }
    expected = Counter(
        {
            (
                "Frost",
                "SECTION_COMMENT_ONE",
                "SECTION_ANCHOR alpha beta gamma.",
                "body",
            ): 4,
            (
                "Frost",
                "DRAWING_COMMENT_TWO",
                "DRAWING_ANCHOR textbox body.",
                "drawing",
            ): 3,
            ("Frost", "CELL_COMMENT_THREE", "CELL_RIGHT right body.", "cell"): 1,
            (
                "OpenHanji",
                "Please review this paragraph.",
                "SECOND_PARAGRAPH delta epsilon zeta.",
                "body",
            ): 1,
            (
                "OpenHanji",
                "Please review the arc text.",
                "OpenHanji keeps text with its source drawing.",
                "drawing",
            ): 1,
            (
                "OpenHanji",
                "Please review the polygon text.",
                "OpenHanji preserves document text and comment ownership.",
                "drawing",
            ): 1,
            (
                "OpenHanji",
                "Please review the text inside the ellipse.",
                "OpenHanji preserves document text and comment ownership.",
                "drawing",
            ): 1,
        }
    )
    actual = Counter()
    comments = list(doc.iter_comments())
    assert len(fields) == len(comments) == len({c["comment_id"] for c in comments})
    for comment in comments:
        assert comment["body_status"] == comment["anchor_status"] == "resolved"
        assert comment["thread_status"] == "root"
        assert comment.get("parent_id") is None
        owner = visits[fields[comment["comment_id"]]["owner_id"]]
        if "/cells/" in owner.node_id:
            kind = "cell"
        elif owner.parent_id and isinstance(
            visits[owner.parent_id].node, openhanji.Drawing
        ):
            kind = "drawing"
        else:
            assert owner.parent_id is None
            kind = "body"
        actual[comment["author"], comment["text"], owner.node.text, kind] += 1
    assert actual == expected
    for render in (doc.to_text, doc.to_markdown):
        for view in ("original", "final", "all"):
            output = render(revision_view=view)
            assert all(comment["text"] not in output for comment in comments)
    assert doc.to_json(schema_version=2) == before
    assert path.read_bytes() == source

@pytest.mark.parametrize("entry", COMMENT_CASES, ids=lambda entry: entry["path"])
def test_vendor_comments_preserve_authors_anchors_and_owned_bodies(entry):
    path = FIXTURES / entry["path"]
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    assert digest == entry["sha256"]
    doc = openhanji.open(path)
    for name, value in entry.get("metadata_expected", {}).items():
        assert getattr(doc.metadata, name) == value
    before = doc.to_json(schema_version=2)
    VALIDATOR.validate(json.loads(before))
    records = list(doc.iter_comments())
    assert len(records) == len(entry["comments_expected"])
    comments = {comment["comment_id"]: comment for comment in records}
    fields = {
        field["field_id"]: field
        for field in doc.iter_fields()
        if field.get("field_type") == "MEMO"
    }
    visits = {visit.node_id: visit for visit in doc.walk()}
    if "drawing_geometry_expected" in entry:
        drawings = [
            visit.node
            for visit in visits.values()
            if isinstance(visit.node, openhanji.Drawing)
        ]
        expected_drawings = entry["drawing_geometry_expected"]
        assert len(drawings) == len(expected_drawings)
        for drawing, expected in zip(drawings, expected_drawings):
            assert {key: drawing.geometry[key] for key in expected} == expected
    assert comments.keys() == {
        expected["id"] for expected in entry["comments_expected"]
    }
    exports = [
        render(revision_view=view)
        for view in ("final", "original", "all")
        for render in (doc.to_text, doc.to_markdown)
    ]
    for view, expected in entry.get("revision_text_expected", {}).items():
        assert doc.to_text(revision_view=view) == expected
        assert doc.to_markdown(revision_view=view) == expected.replace(
            "_", "\\_"
        ).replace("\n", "\n\n")
    if "numbering_expected" in entry:
        numbering = {
            item["source_ref"]: item
            for section in doc.sections
            for item in section.annotations
            if item.get("type") == "numbering"
        }
        assert len(numbering) == len(entry["numbering_expected"])
        numbered_exports = [
            doc.to_text(numbering="source"),
            doc.to_markdown(numbering="source"),
        ]
        for expected in entry["numbering_expected"]:
            item = numbering[expected["source_ref"]]
            assert item["status"] == "resolved"
            assert item["label"] == expected["label"]
            assert item["definition_id"] == expected["definition_id"]
            owner = visits[expected["owner_path"]].node
            assert owner.source_ref == expected["source_ref"]
            assert owner.text == expected["text"]
            prefix = expected["label"] + " " if expected["label"] else ""
            assert numbered_exports[0].count(prefix + expected["text"]) == 1
            assert (
                numbered_exports[1].count(prefix + expected["text"].replace("_", "\\_"))
                == 1
            )
    for expected in entry.get("character_revision_expected", []):
        paragraph = visits[expected["owner_path"]].node
        assert paragraph.text == expected["text"]
        (run,) = paragraph.runs
        properties = ("bold", "italic", "underline", "font_size", "font_face", "color")
        for name in properties:
            if name in expected:
                assert getattr(run, name) == expected[name]
        if expected["original_shape_id"] is None:
            assert run.revision is None
        else:
            snapshot = run.revision["formatting"]
            assert (
                snapshot["original_character_shape_id"] == expected["original_shape_id"]
            )
            for name in properties:
                if "original_" + name in expected:
                    assert snapshot["original"][name] == expected["original_" + name]
        assert expected["markdown_final"] in doc.to_markdown().splitlines()
        assert (
            expected["markdown_original"]
            in doc.to_markdown(revision_view="original").splitlines()
        )
        for view in ("final", "original"):
            source_line = expected.get("source_markdown_" + view)
            if source_line is not None:
                assert (
                    source_line
                    in doc.to_markdown(
                        revision_view=view, numbering="source"
                    ).splitlines()
                )
    if entry.get("paragraph_revision_expected"):
        original = {
            visit.node_id: visit.node
            for visit in doc._revision_projection("original").walk()
        }
        for expected in entry["paragraph_revision_expected"]:
            paragraph = visits[expected["owner_path"]].node
            projected = original[expected["owner_path"]]
            assert paragraph.text == projected.text == expected["text"]
            assert paragraph.align == expected["align"]
            assert projected.align == expected["original_align"]
            assert (
                paragraph.formatting["paragraph_shape_id"]
                == expected["current_shape_id"]
            )
            assert (
                projected.formatting["paragraph_shape_id"]
                == expected["original_shape_id"]
            )
            snapshots = [
                item["formatting_revision"]
                for section in doc.sections
                for item in section.annotations
                if item.get("formatting_revision", {}).get("kind") == "paragraph"
                and item.get("source_ref") == paragraph.source_ref
            ]
            assert len(snapshots) == (1 if expected["change_id"] is not None else 0)
            if snapshots:
                assert snapshots[0]["change_id"] == expected["change_id"]
    for expected in entry["comments_expected"]:
        comment = comments[expected["id"]]
        assert comment["author"] == expected["author"]
        assert comment["text"] == expected["text"]
        assert comment["body_status"] == comment["anchor_status"] == "resolved"
        assert comment.get("parent_id") == expected["parent"]
        assert comment["thread_status"] == expected["thread_status"]
        for name, value in expected["source"].items():
            assert comment[name] == value
        owner_id = fields[expected["id"]]["owner_id"]
        assert owner_id == expected["owner_path"]
        assert visits[owner_id].node.text == expected["paragraph"]
        assert all(comment["text"] not in output for output in exports)
    assert doc.to_json(schema_version=2) == before
    assert hashlib.sha256(path.read_bytes()).hexdigest() == digest


@pytest.mark.parametrize(
    "entry", MANIFEST["owned_formatting_cases"], ids=lambda entry: entry["tracked"]
)
def test_owned_formatting_history_matches_editor_rejection(entry):
    paths = {
        state: FIXTURES / entry[state] for state in ("tracked", "rejected")
    }
    sources = {state: path.read_bytes() for state, path in paths.items()}
    documents = {
        state: openhanji.open(data, with_images=True)
        for state, data in sources.items()
    }
    tracked, rejected = documents["tracked"], documents["rejected"]
    before = tracked.to_json(schema_version=2)
    original = tracked._revision_projection("original")
    visits = {
        state: {visit.node_id: visit.node for visit in doc.walk()}
        for state, doc in (
            ("tracked", tracked), ("rejected", rejected), ("original", original)
        )
    }
    properties = ("bold", "italic", "underline", "font_size", "font_face", "color")
    for expected in entry["owners"]:
        paragraphs = {
            state: nodes[expected["path"]] for state, nodes in visits.items()
        }
        assert all(
            isinstance(paragraph, openhanji.Paragraph)
            and paragraph.text == expected["text"]
            for paragraph in paragraphs.values()
        )
        runs = {}
        for state, paragraph in paragraphs.items():
            (runs[state],) = paragraph.runs
        assert runs["tracked"].italic
        assert not runs["rejected"].italic
        assert runs["rejected"].revision is None
        snapshot = runs["tracked"].revision["formatting"]
        assert snapshot["original_character_shape_id"] == "0"
        for name in properties:
            assert snapshot["original"][name] == getattr(runs["rejected"], name)
            assert getattr(runs["original"], name) == getattr(runs["rejected"], name)
        for doc in (tracked, original, rejected):
            assert expected["text"] in doc.to_markdown()
        if "/headers/" not in expected["path"] and "/footers/" not in expected["path"]:
            emphasis = (
                "<em>" + expected["text"] + "</em>"
                if "/rows/" in expected["path"] or "/runs/" in expected["path"]
                else "_" + expected["text"] + "_"
            )
            assert emphasis in tracked.to_markdown()
    body_changes = [
        visits["tracked"][f"sections/0/blocks/{index}"].runs[0].revision[
            "formatting"
        ]["change_id"]
        for index in (5, 6)
    ]
    assert len(set(body_changes)) == 1
    paragraph_changes = []
    for expected in entry["paragraph_owners"]:
        current = visits["tracked"][expected["path"]]
        projected = visits["original"][expected["path"]]
        saved = visits["rejected"][expected["path"]]
        assert current.text == projected.text == saved.text == expected["text"]
        assert current.align.lower() == "center"
        assert projected.align == saved.align
        assert saved.align.lower() == "justify"
        assert (projected.style, projected.level) == (saved.style, saved.level)
        (snapshot,) = [
            item["formatting_revision"]
            for section in tracked.sections for item in section.annotations
            if item.get("source_ref") == current.source_ref
            and item.get("formatting_revision", {}).get("kind") == "paragraph"
        ]
        assert snapshot["original_paragraph_shape_id"] == (
            projected.formatting["paragraph_shape_id"]
        )
        paragraph_changes.append(snapshot["change_id"])
    assert len(set(paragraph_changes[:3])) == 1
    assert paragraph_changes[3] != paragraph_changes[0]
    comment_owners = {}
    for state, doc in documents.items():
        fields = {
            field["field_id"]: field
            for field in doc.iter_fields() if field.get("field_type") == "MEMO"
        }
        comments = list(doc.iter_comments())
        assert len(comments) == 18
        comment_owners[state] = Counter(
            (
                comment["author"], comment["text"],
                fields[comment["comment_id"]]["owner_id"],
            )
            for comment in comments
        )
        (comment,) = [
            comment for comment in comments
            if comment["text"] == "Please review this paragraph."
        ]
        assert comment["author"] == "OpenHanji"
        assert comment["anchor_status"] == comment["body_status"] == "resolved"
        assert comment.get("parent_id") is None
        assert comment["thread_status"] == "root"
        owner = fields[comment["comment_id"]]["owner_id"]
        assert visits[state][owner].text == "SECOND_PARAGRAPH delta epsilon zeta."
    assert comment_owners["tracked"] == comment_owners["rejected"]
    for state, doc in documents.items():
        assert hashlib.sha256(sources[state]).hexdigest() == entry[state + "_sha256"]
        assert doc.metadata.author == "OpenHanji"
        assert doc.metadata.subject == "Copyright property of OpenHanji"
        VALIDATOR.validate(json.loads(doc.to_json(schema_version=2)))
    VALIDATOR.validate(json.loads(original.to_json(schema_version=2)))
    assert [image.data for image in original.iter_images()] == [
        image.data for image in rejected.iter_images()
    ]
    assert original.to_text() == rejected.to_text()
    assert original.to_markdown() == rejected.to_markdown()
    assert tracked.to_json(schema_version=2) == before
    assert all(path.read_bytes() == sources[state] for state, path in paths.items())


@pytest.mark.parametrize(
    "entry", MANIFEST["table_caption_cases"], ids=lambda entry: entry["tracked"]
)
def test_table_caption_formatting_matches_editor_rejection(entry):
    paths = {state: FIXTURES / name for state, name in entry.items()}
    sources = {state: path.read_bytes() for state, path in paths.items()}
    documents = {state: openhanji.open(data) for state, data in sources.items()}
    captions = {}
    for state, doc in documents.items():
        visits = {visit.node_id: visit for visit in doc.walk()}
        (caption,) = [
            visit for visit in visits.values()
            if isinstance(visit.node, openhanji.Paragraph)
            and visit.node.text == "OpenHanji retains table captions."
        ]
        assert isinstance(visits[caption.parent_id].node, openhanji.Table)
        assert "/caption/" in caption.node_id
        (captions[state],) = caption.node.runs
        VALIDATOR.validate(json.loads(doc.to_json(schema_version=2)))
    assert captions["tracked"].bold
    assert not captions["rejected"].bold
    snapshot = captions["tracked"].revision["formatting"]["original"]
    for name in ("bold", "italic", "underline", "font_size", "font_face", "color"):
        assert snapshot[name] == getattr(captions["rejected"], name)
    assert documents["tracked"].to_markdown(revision_view="original") == (
        documents["rejected"].to_markdown()
    )
    assert documents["tracked"].to_text() == documents["rejected"].to_text()
    assert all(path.read_bytes() == sources[state] for state, path in paths.items())


@pytest.mark.parametrize(
    "entry", MANIFEST["revision_cases"], ids=lambda entry: entry["tracked"]
)
def test_revision_views_match_saved_results(entry):
    paths = {state: FIXTURES / name for state, name in entry.items()}
    source = {state: path.read_bytes() for state, path in paths.items()}
    documents = {
        state: openhanji.open(data, with_images=True) for state, data in source.items()
    }
    tracked = documents["tracked"]
    before = tracked.to_json(schema_version=2)
    VALIDATOR.validate(json.loads(before))
    for view, state in (("final", "accepted"), ("original", "rejected")):
        expected = documents[state]
        assert tracked.to_text(revision_view=view) == expected.to_text()
        actual_md, expected_md = [
            re.sub(
                r'(?<=!\[)image_\d+(?=\])|(?<=alt=")image_\d+(?=")',
                "image",
                markdown,
            )
            for markdown in (
                tracked.to_markdown(revision_view=view), expected.to_markdown()
            )
        ]
        assert actual_md == expected_md
        projected = tracked._revision_projection(view)
        VALIDATOR.validate(json.loads(projected.to_json(schema_version=2)))
        assert [image.data for image in projected.iter_images()] == [
            image.data for image in expected.iter_images()
        ]
    assert tracked.to_json(schema_version=2) == before
    assert all(path.read_bytes() == source[state] for state, path in paths.items())


@pytest.mark.parametrize("extension", ["hwp", "hwpx"])
def test_revision_views_match_independent_editor_results(extension):
    paths = {
        state: FIXTURES / f"openhanji-revisions-{state}.{extension}"
        for state in ("baseline", "tracked", "accepted", "rejected")
    }
    source = {state: path.read_bytes() for state, path in paths.items()}
    documents = {
        state: openhanji.open(data, with_images=True) for state, data in source.items()
    }
    tracked = documents["tracked"]
    before = tracked.to_json(schema_version=2)
    VALIDATOR.validate(json.loads(before))
    assert documents["baseline"].to_text() == documents["rejected"].to_text()
    for view, state in (("final", "accepted"), ("original", "rejected")):
        expected = documents[state]
        assert tracked.to_text(revision_view=view) == expected.to_text()
        assert tracked.to_markdown(revision_view=view) == expected.to_markdown()
        projected = tracked._revision_projection(view)
        paragraphs = [
            visit.node
            for visit in projected.walk()
            if isinstance(visit.node, openhanji.Paragraph)
        ]
        if view == "original":
            paragraph = next(
                p for p in paragraphs if p.text == "Schema 2 preserves owned nodes."
            )
            assert paragraph.level == 1
        else:
            assert any(
                p.text == "Export JSON, Markdown or plain text."
                "Schema 2 preserves owned nodes."
                for p in paragraphs
            )
        assert [image.data for image in projected.iter_images()] == [
            image.data for image in expected.iter_images()
        ]
    assert tracked.to_json(schema_version=2) == before
    assert all(path.read_bytes() == source[state] for state, path in paths.items())
