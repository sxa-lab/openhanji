"""Schema-v2 structure and semantic ownership checks for the current model."""

import copy
import json
from dataclasses import FrozenInstanceError
from pathlib import Path

import jsonschema
import pytest

import openhanji
from openhanji.diagnostics import ExtractionReport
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

SCHEMA_PATH = (
    Path(__file__).parents[2]
    / "src/openhanji/schemas/document-v2.schema.json"
)
SCHEMA = json.loads(SCHEMA_PATH.read_text())
VALIDATOR = jsonschema.Draft202012Validator(SCHEMA)


@pytest.fixture
def document():
    nested = Table(rows=[Row(cells=[Cell(blocks=[Paragraph(text="nested")])])])
    outer = Table(rows=[Row(cells=[Cell(
        row=0, column=1, col_span=2,
        blocks=[Paragraph(text="cell"), nested, ImageRef(data=b"image")],
    )])])
    return Document(sections=[
        Section(
            index=7, source_path="Contents/section0.xml",
            headers=[Paragraph(text="header")],
            blocks=[Paragraph(text="body", runs=[Run("body", bold=True)]), outer],
            footers=[ImageRef(caption="footer")],
        ),
        Section(index=12, source_path="Contents/section1.xml",
                blocks=[Paragraph(text="second section")]),
    ])


def assert_references_resolve(data):
    """JSON Schema cannot enforce cross-array ID ownership and resolution."""
    nodes = {node["id"]: node for node in data["nodes"]}
    assert len(nodes) == len(data["nodes"]), "duplicate node IDs"
    references = []
    for section_index, section in enumerate(data["sections"]):
        for region in ("headers", "blocks", "footers"):
            for index, node_id in enumerate(section[region]):
                assert node_id == f"sections/{section_index}/{region}/{index}"
                assert node_id in nodes, "dangling section reference"
                assert nodes[node_id]["parent_id"] is None
                assert nodes[node_id]["source"]["part"] == section["source_path"]
                references.append(node_id)
    for node in nodes.values():
        if node["type"] == "table":
            for row_index, row in enumerate(node["rows"]):
                for cell_index, cell in enumerate(row["cells"]):
                    for index, child in enumerate(cell["children"]):
                        prefix = f'{node["id"]}/rows/{row_index}/cells/{cell_index}'
                        assert child == f"{prefix}/{index}"
                        assert child in nodes, "dangling table reference"
                        assert nodes[child]["parent_id"] == node["id"]
                        assert nodes[child]["source"]["part"] == node["source"]["part"]
                        references.append(child)
    assert len(references) == len(set(references)), "multiple ownership"
    assert set(references) == set(nodes), "unowned node"


def test_walk_visits_regions_and_nested_content_in_order(document):
    visits = list(document.walk())
    assert [visit.node_id for visit in visits] == [
        "sections/0/headers/0", "sections/0/blocks/0", "sections/0/blocks/1",
        "sections/0/blocks/1/rows/0/cells/0/0",
        "sections/0/blocks/1/rows/0/cells/0/1",
        "sections/0/blocks/1/rows/0/cells/0/1/rows/0/cells/0/0",
        "sections/0/blocks/1/rows/0/cells/0/2",
        "sections/0/footers/0", "sections/1/blocks/0",
    ]
    assert visits[3].parent_id == visits[2].node_id
    assert visits[5].parent_id == visits[4].node_id
    assert visits[0].parent_id is None
    assert visits[5].source_path == "Contents/section0.xml"
    assert visits[-1].source_path == "Contents/section1.xml"
    with pytest.raises(FrozenInstanceError):
        visits[0].node_id = "changed"


def test_recursive_iterators_include_nested_and_region_content(document):
    assert len(document.tables) == 1
    assert len(list(document.iter_tables())) == 2
    assert document.images == []
    assert [image.caption for image in document.iter_images()] == [None, "footer"]
    assert len({id(visit.node) for visit in document.walk()}) == 9


def test_schema2_validates_and_contains_owned_nodes_once(document):
    jsonschema.Draft202012Validator.check_schema(SCHEMA)
    data = json.loads(document.to_json(schema_version=2))
    VALIDATOR.validate(data)
    assert_references_resolve(data)
    tables = [node for node in data["nodes"] if node["type"] == "table"]
    assert len(tables) == 2
    assert len(data["nodes"]) == 9
    assert tables[0]["rows"][0]["cells"][0]["column"] == 1
    assert tables[0]["rows"][0]["cells"][0]["col_span"] == 2
    assert all("blocks" not in cell for table in tables
               for row in table["rows"] for cell in row["cells"])


def test_empty_document_schema2_is_valid():
    data = json.loads(Document().to_json(schema_version=2))
    VALIDATOR.validate(data)
    assert_references_resolve(data)
    assert data["nodes"] == data["sections"] == []
    assert data["report"] == {"status": "complete", "diagnostics": []}


def test_same_source_has_stable_ids_and_serialization():
    path = (Path(__file__).parents[1] / "test_files/hwpx"
            / "sxa_owpml-structure-coverage.hwpx")
    first = openhanji.open(path)
    second = openhanji.open(path)
    assert [visit.node_id for visit in first.walk()] == [
        visit.node_id for visit in second.walk()
    ]
    first_data = json.loads(first.to_json(schema_version=2))
    second_data = json.loads(second.to_json(schema_version=2))
    assert first_data == second_data
    VALIDATOR.validate(first_data)
    assert_references_resolve(first_data)


@pytest.mark.parametrize("operation", ["walk", "iter_tables", "iter_images", "json"])
@pytest.mark.parametrize("cycle", [False, True])
def test_rejects_multiple_owners_and_cycles(operation, cycle):
    table = Table(rows=[Row(cells=[Cell()])])
    if cycle:
        table.rows[0].cells[0].blocks.append(table)
        doc = Document(body=[table])
    else:
        paragraph = Paragraph(text="shared")
        table.rows[0].cells[0].blocks.append(paragraph)
        doc = Document(body=[paragraph, table])
    with pytest.raises(ValueError, match="multiple owners or a cycle"):
        if operation == "json":
            doc.to_json(schema_version=2)
        else:
            list(getattr(doc, operation)())


def test_equal_but_distinct_nodes_have_independent_owners():
    doc = Document(body=[Paragraph(text="same"), Paragraph(text="same")])
    assert len(list(doc.walk())) == 2
    assert_references_resolve(json.loads(doc.to_json(schema_version=2)))


@pytest.mark.parametrize("status", ["complete", "partial", "cancelled"])
def test_extraction_report_statuses_and_diagnostics(status):
    report = ExtractionReport(cancelled=status == "cancelled")
    if status != "complete":
        report.add("unknown_control", "Control unavailable", "Contents/section0.xml")
        report.add("unknown_control", "Control unavailable", "Contents/section0.xml")
        assert len(report.diagnostics) == 1
    assert report.status == status
    data = json.loads(Document(report=report).to_json(schema_version=2))
    VALIDATOR.validate(data)
    assert data["report"]["status"] == status


def test_cancelled_report_does_not_require_a_diagnostic():
    report = ExtractionReport(cancelled=True)
    assert report.to_dict() == {"status": "cancelled", "diagnostics": []}


@pytest.mark.parametrize("mutation", ["extra", "version", "node", "status", "embedded"])
def test_schema_rejects_invalid_structure(document, mutation):
    data = json.loads(document.to_json(schema_version=2))
    if mutation == "extra":
        data["unexpected"] = True
    elif mutation == "version":
        data["schema_version"] = 1
    elif mutation == "node":
        del data["nodes"][0]["id"]
    elif mutation == "status":
        data["report"]["status"] = "partial"
    else:
        table = next(node for node in data["nodes"] if node["type"] == "table")
        table["rows"][0]["cells"][0]["blocks"] = []
    with pytest.raises(jsonschema.ValidationError):
        VALIDATOR.validate(data)


@pytest.mark.parametrize("mutation", ["dangling", "parent", "duplicate", "unowned"])
def test_reference_assertions_detect_graph_errors(document, mutation):
    data = copy.deepcopy(json.loads(document.to_json(schema_version=2)))
    if mutation == "dangling":
        data["nodes"].pop(0)
    elif mutation == "parent":
        data["nodes"][3]["parent_id"] = None
    elif mutation == "duplicate":
        data["nodes"].append(copy.deepcopy(data["nodes"][0]))
    else:
        data["sections"][1]["blocks"] = []
    VALIDATOR.validate(data)  # Structural validation alone cannot detect this.
    with pytest.raises(AssertionError):
        assert_references_resolve(data)
