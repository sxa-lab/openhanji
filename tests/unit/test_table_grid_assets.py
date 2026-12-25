import hashlib

import pytest

from openhanji.document import Cell, Document, ImageRef, Row, Table


def test_grid_keeps_merged_owner_and_skips_covered_positions():
    merged = Cell(row_span=2)
    right = Cell()
    below = Cell()
    table = Table(rows=[Row([merged, right]), Row([below])])
    grid = table.grid()
    assert grid[0, 0] is grid[1, 0] is merged
    assert grid[0, 1] is right
    assert grid[1, 1] is below


def test_explicit_grid_overlap_rejected():
    table = Table(rows=[Row([Cell(row=0, column=0), Cell(row=0, column=0)])])
    with pytest.raises(ValueError, match="Overlapping"):
        table.grid()


def test_grid_limits_before_expansion():
    with pytest.raises(ValueError, match="limit"):
        Table(rows=[Row([Cell(row_span=1000000, col_span=1000000)])]).grid()


def test_assets_deduplicate_payload_without_removing_placements(tmp_path):
    doc = Document(
        body=[
            ImageRef(data=b"asset", format="png"),
            ImageRef(data=b"asset", format="png"),
        ]
    )
    result = doc.export_assets(tmp_path)
    assert len(result) == 1
    assert len(list(doc.iter_images())) == 2
    assert len(list(tmp_path.iterdir())) == 1
    assert doc.export_assets(tmp_path) == result


def test_asset_destination_symlink_rejected(tmp_path):
    target = tmp_path / "outside"
    target.write_bytes(b"asset")
    digest = hashlib.sha256(b"asset").hexdigest()
    (tmp_path / f"{digest}.png").symlink_to(target)
    with pytest.raises(ValueError, match="conflict"):
        Document(body=[ImageRef(data=b"asset", format="png")]).export_assets(tmp_path)


def test_schema2_references_assets_and_inlines_each_payload_once():
    import json

    doc = Document(
        body=[
            ImageRef(data=b"asset", format="png"),
            ImageRef(data=b"asset", format="png"),
        ]
    )
    references = json.loads(doc.to_json(schema_version=2))
    assert len(references["resources"]) == 1
    assert all(node["data"] is None for node in references["nodes"])
    assert next(iter(references["resources"].values()))["data"] is None
    inline = json.loads(doc.to_json(schema_version=2, asset_policy="inline"))
    assert next(iter(inline["resources"].values()))["data"] == "YXNzZXQ="
    assert inline["nodes"][0]["resource_id"] == inline["nodes"][1]["resource_id"]


def test_image_positional_constructor_remains_compatible():
    image = ImageRef(1, 2, "caption", 300, 200, b"asset", "png")
    assert (image.index, image.image_seq, image.caption) == (1, 2, "caption")
    assert (image.width, image.height, image.data, image.format) == (
        300,
        200,
        b"asset",
        "png",
    )
    assert image.source_ref is None
