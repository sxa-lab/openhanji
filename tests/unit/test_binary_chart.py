import struct

import pytest

from openhanji.exceptions import CorruptedFileError, NotSupportedError
from openhanji.parsers.binary_chart import read_binary_grid


def grid(values=None, rows=2, cols=2, collection_count=0):
    classes = {1}
    names = {
        2: "VtMatrix",
        3: "VtCollection",
        4: "VtObject",
        5: "VtString",
        6: "VtValue",
        7: "VtDouble",
    }

    def cls(ref):
        if ref in classes:
            return struct.pack("<I", ref)
        classes.add(ref)
        name = names[ref].encode() + b"\0"
        return struct.pack("<IH", ref, len(name)) + name + struct.pack("<H", 1)

    data = (
        bytes.fromhex("00000100")
        + bytes(40)
        + struct.pack("<H", 11)
        + b"VtDataGrid\0"
        + struct.pack("<H", 1)
        + cls(2)
        + cls(3)
        + struct.pack("<H", collection_count)
        + cls(4)
        + struct.pack("<HH", rows, cols)
    )
    for index, value in enumerate(values or [None, "series", "category", 3.5]):
        if value is None:
            data += bytes.fromhex("ffffffff")
            continue
        data += struct.pack("<I", index + 2)
        if isinstance(value, str):
            raw = value.encode("cp949") + bytes(2) + value.encode("utf-16le") + bytes(2)
            data += cls(5) + struct.pack("<H", len(raw)) + raw + b"\x99"
        else:
            data += cls(7) + struct.pack("<d", value) + b"\xff\xff"
        data += cls(6) + cls(4)
    return data


def test_binary_data_grid_keeps_series_categories_and_finite_values():
    result = read_binary_grid(grid(), max_points=100, checkpoint=lambda: None)
    assert result["storage_format"] == "legacyDataGrid"
    assert result["chart_type"] == "" and result["chart_types"] == []
    assert result["series"][0]["name"] == "series"
    assert result["series"][0]["categories"] == {0: "category"}
    assert result["series"][0]["values"] == {0: "3.5"}
    assert result["source_part"] == "Contents"


@pytest.mark.parametrize("value", [float("nan"), float("inf")])
def test_binary_grid_rejects_nonfinite_values(value):
    with pytest.raises(CorruptedFileError):
        read_binary_grid(
            grid([None, "s", "c", value]), max_points=100, checkpoint=lambda: None
        )


def test_binary_grid_checks_dimensions_before_allocation():
    with pytest.raises(NotSupportedError):
        read_binary_grid(
            grid(rows=65535, cols=65535), max_points=100, checkpoint=lambda: None
        )


def test_binary_grid_truncation_and_unknown_storage_are_distinct():
    assert (
        read_binary_grid(b"unrelated", max_points=100, checkpoint=lambda: None) is None
    )
    with pytest.raises(CorruptedFileError):
        read_binary_grid(grid()[:-1], max_points=100, checkpoint=lambda: None)


def test_binary_grid_checkpoint_error_identity():
    error = RuntimeError("cancel")

    def stop():
        raise error

    with pytest.raises(RuntimeError) as exc:
        read_binary_grid(grid(), max_points=100, checkpoint=stop)
    assert exc.value is error


@pytest.mark.parametrize("collection_count", [2, 3])
def test_unsupported_binary_collection_layout_is_not_interpreted(collection_count):
    assert (
        read_binary_grid(
            grid(collection_count=collection_count),
            max_points=100,
            checkpoint=lambda: None,
        )
        is None
    )


def observed_grid(collection_header=3, **kwargs):
    body = grid(collection_count=collection_header, **kwargs)
    chart = (
        b"\0\0\0\0" + struct.pack("<IH", 0, 8) + b"VtChart\0" + struct.pack("<HI", 6, 1)
    )
    payload = body[:32] + bytes(4) + chart + struct.pack("<I", 1) + body[44:]
    return payload[:32] + struct.pack("<I", len(payload) - 36) + payload[36:]


def test_observed_grid_retains_slots_without_inventing_series_orientation():
    payload = observed_grid(values=[None, "name", "label", -0.0])
    result = read_binary_grid(payload, max_points=100, checkpoint=lambda: None)
    assert result is not None
    assert result["supported"] is False and result["series"] == []
    assert result["chart_type"] == "" and result["chart_types"] == []
    source = result["stored_grid"]
    assert (source["rows"], source["columns"], source["collection_header"]) == (2, 2, 3)
    cells = source["cells"]
    assert [(c["row"], c["column"]) for c in cells] == [(0, 0), (0, 1), (1, 0), (1, 1)]
    assert [c["value"] for c in cells] == [None, "name", "label", -0.0]
    assert [c["object_id"] for c in cells] == [None, 3, 4, 5]
    assert [c["storage_type"] for c in cells] == [
        "null",
        "VtString",
        "VtString",
        "VtDouble",
    ]
    assert (
        bytes.fromhex("".join(c["payload_hex"] for c in cells))
        == payload[source["offset"] : source["end_offset"]]
    )
    for cell in cells:
        assert (
            bytes.fromhex(cell["payload_hex"])
            == payload[cell["offset"] : cell["end_offset"]]
        )
    assert "orientation" in result["unsupported_reasons"][0]


@pytest.mark.parametrize("mutation", ["extent", "version", "decoy"])
def test_raw_grid_requires_sequential_observed_archive_prelude(mutation):
    payload = bytearray(observed_grid())
    if mutation == "extent":
        struct.pack_into("<I", payload, 32, len(payload))
    elif mutation == "version":
        struct.pack_into("<H", payload, 54, 5)
    else:
        payload[46:54] = b"Unknown\0"
    assert (
        read_binary_grid(bytes(payload), max_points=100, checkpoint=lambda: None)
        is None
    )


def test_raw_grid_retained_text_uses_chart_text_limit():
    from openhanji.parsers.hwpx_charts import validate_chart_cache

    result = read_binary_grid(observed_grid(), max_points=100, checkpoint=lambda: None)
    with pytest.raises(NotSupportedError, match="text unit"):
        validate_chart_cache(result, 3, lambda: None)


@pytest.mark.parametrize("suffix", ["hwp", "hwpx"])
def test_raw_grid_survives_document_schema_exports_and_resource_ownership(
    tmp_path, suffix
):
    import json
    from importlib.resources import files

    import jsonschema

    import openhanji
    from openhanji.exceptions import UnknownRecordError
    from tests.helpers.hwp_fixtures import write_ole
    from tests.unit.test_hwp_charts import document as hwp_document
    from tests.unit.test_hwpx_ole_charts import document as hwpx_document

    raw = observed_grid()
    if suffix == "hwp":
        storage = tmp_path / "raw-grid.cfb"
        write_ole(storage, {"Contents": raw})
        payload = storage.read_bytes()
        path = hwp_document(tmp_path, payload)
    else:
        path, payload = hwpx_document(tmp_path, raw)
    doc = openhanji.open(path)
    (chart,) = doc.charts
    assert not doc.tables and chart.data["series"] == []
    assert chart.data["stored_grid"]["cells"][3]["value"] == 3.5
    source = doc.to_json(schema_version=2)
    schema = json.loads(
        files("openhanji").joinpath("schemas/document-v2.schema.json").read_text()
    )
    jsonschema.validate(json.loads(source), schema)
    assert '"stored_grid"' in source
    assert chart.to_dict()["data"]["stored_grid"] == chart.data["stored_grid"]
    assert doc.to_text() == "before\nafter"
    assert "series" not in doc.to_markdown() and "category" not in doc.to_markdown()
    assert doc.to_json(schema_version=2) == source
    (resource,) = openhanji.load_resources(path, with_references=True)
    assert resource.payload == payload
    assert resource.references[0].source_ref == chart.source_ref
    assert doc.report.status == "partial"
    with pytest.raises(UnknownRecordError, match="chart cache"):
        openhanji.open(path, strict=True)


def test_raw_grid_checks_point_budget_and_mid_grid_cancellation():
    payload = observed_grid()
    with pytest.raises(NotSupportedError, match="point limit"):
        read_binary_grid(payload, max_points=3, checkpoint=lambda: None)
    calls = 0
    error = RuntimeError("cancel during grid")

    def checkpoint():
        nonlocal calls
        calls += 1
        if calls == 4:
            raise error

    with pytest.raises(RuntimeError) as exc:
        read_binary_grid(payload, max_points=100, checkpoint=checkpoint)
    assert exc.value is error
    assert read_binary_grid(payload, max_points=100, checkpoint=lambda: None)[
        "stored_grid"
    ]


def test_raw_grid_does_not_recover_partial_or_duplicate_objects():
    payload = observed_grid()
    parsed = read_binary_grid(payload, max_points=100, checkpoint=lambda: None)[
        "stored_grid"
    ]
    broken = bytearray(payload)
    cells = parsed["cells"]
    struct.pack_into("<I", broken, cells[3]["offset"], cells[2]["object_id"])
    assert (
        read_binary_grid(bytes(broken), max_points=100, checkpoint=lambda: None) is None
    )
    broken = payload[: parsed["end_offset"] - 1]
    broken = broken[:32] + struct.pack("<I", len(broken) - 36) + broken[36:]
    with pytest.raises(CorruptedFileError, match="Truncated"):
        read_binary_grid(broken, max_points=100, checkpoint=lambda: None)


def test_raw_grid_checks_metadata_budget_before_payload_hex_allocation():
    payload = observed_grid()
    with pytest.raises(NotSupportedError, match="metadata byte limit"):
        read_binary_grid(
            payload, max_points=100, checkpoint=lambda: None, max_metadata_bytes=64
        )
    expected = read_binary_grid(payload, max_points=100, checkpoint=lambda: None)
    assert (
        read_binary_grid(
            payload, max_points=100, checkpoint=lambda: None, max_metadata_bytes=10000
        )
        == expected
    )


def test_embedded_raw_grid_reserves_metadata_after_stream_bytes(tmp_path):
    from openhanji.parsers.hwp_charts import read_chart
    from tests.helpers.hwp_fixtures import write_ole

    raw = observed_grid()
    storage = tmp_path / "bounded-chart.cfb"
    write_ole(storage, {"Contents": raw})
    with pytest.raises(NotSupportedError, match="metadata byte limit"):
        read_chart(
            storage.read_bytes(),
            max_part_bytes=10000,
            max_document_bytes=len(raw) + 64,
            max_parts=100,
            max_depth=100,
            max_elements=100,
            checkpoint=lambda: None,
        )
