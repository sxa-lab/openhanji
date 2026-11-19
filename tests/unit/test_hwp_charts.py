import hashlib
import json
import struct

import pytest

import openhanji
from openhanji.document import Drawing
from openhanji.exceptions import (
    CorruptedFileError,
    NotSupportedError,
    UnknownRecordError,
)
from openhanji.parsers.hwp import HwpParser
from openhanji.parsers.hwp_charts import read_chart
from tests.helpers.hwp_fixtures import (
    anchor,
    bindata,
    drawing,
    make_hwp,
    paragraph,
    raw_deflate,
    record,
    shape_component,
    write_ole,
)

CHART = (
    "<chartSpace><chart><plotArea><scatterChart><ser>"
    '<xVal><numRef><f>Sheet!A1</f><numCache><pt idx="4"><v>2</v></pt>'
    '</numCache></numRef></xVal><yVal><numLit><pt idx="4"><v>9</v></pt>'
    "</numLit></yVal></ser></scatterChart></plotArea></chart></chartSpace>"
)


def chart_payload(tmp_path, xml=CHART, part="OOXMLChartContents"):
    storage = tmp_path / "chart-storage.cfb"
    write_ole(storage, {part: xml.encode()})
    payload = storage.read_bytes()
    return struct.pack("<I", len(payload)) + payload


def document(tmp_path, payload):
    component = shape_component(
        "$ole",
        record(84, struct.pack("<IiiH", 1, 7200, 7200, 1) + bytes(16), 3),
        root=True,
    )
    return make_hwp(
        tmp_path / "chart.hwp",
        body={
            0: paragraph("before\r")
            + paragraph(anchor("gso ") + b"\r\0")
            + drawing(component)
            + paragraph("after\r")
        },
        docinfo=bindata(extension="ole"),
        assets={"BinData/BIN0001.ole": raw_deflate(payload)},
    )


def test_hwp_cached_chart_retains_values_formula_geometry_and_payload(tmp_path):
    payload = chart_payload(tmp_path)
    path = document(tmp_path, payload)
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    doc = openhanji.open(path, strict=True)
    table = doc.tables[0]
    assert table.semantic["series"][0]["x"] == {"4": "2"}
    assert table.semantic["series"][0]["formulas"]["x"] == ["Sheet!A1"]
    assert table.semantic["source_object"]["geometry"]["unit"] == "hwpunit"
    assert doc.to_text().startswith("before\nChart data\n")
    assert doc.to_text().endswith("\nafter")
    assert "2\t9" in doc.to_text()
    assert table.header_rows == (0,) and all(c.is_header for c in table.rows[0].cells)
    (resource,) = openhanji.load_resources(path, with_references=True)
    assert resource.payload == payload
    assert resource.references[0].source_ref == table.source_ref
    assert json.loads(doc.to_json(schema_version=2))
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before


@pytest.mark.parametrize("xml", ["<chartSpace", "<other/>"])
def test_malformed_embedded_chart_preserves_body_and_raw_records(tmp_path, xml):
    path = document(tmp_path, chart_payload(tmp_path, xml))
    doc = openhanji.open(path)
    assert doc.to_text() == "before\nafter"
    assert doc.report.status == "partial"
    assert any(
        isinstance(v.node, Drawing) and v.node.source_properties.get("raw_records")
        for v in doc.walk()
    )
    with pytest.raises(CorruptedFileError, match="chart"):
        openhanji.open(path, strict=True)


def test_incomplete_cache_retains_available_points_without_evaluating_formula(tmp_path):
    xml = CHART.replace('<numCache><pt idx="4"><v>2</v></pt></numCache>', "")
    path = document(tmp_path, chart_payload(tmp_path, xml))
    doc = openhanji.open(path)
    data = next(
        v.node.source_properties["chart_data"]
        for v in doc.walk()
        if isinstance(v.node, Drawing) and "chart_data" in v.node.source_properties
    )
    assert data["series"][0]["formulas"]["x"] == ["Sheet!A1"]
    assert data["series"][0]["y"] == {"4": "9"}
    assert data["supported"] is False and doc.to_text() == "before\nafter"
    with pytest.raises(UnknownRecordError, match="incomplete embedded chart cache"):
        openhanji.open(path, strict=True)


def test_old_contents_only_chart_is_preserved_as_unsupported(tmp_path):
    path = document(tmp_path, chart_payload(tmp_path, "old chart data", "Contents"))
    doc = openhanji.open(path)
    assert not doc.tables and doc.report.status == "partial"
    assert doc.to_text() == "before\nafter"
    with pytest.raises(UnknownRecordError):
        openhanji.open(path, strict=True)


def test_legacy_grid_chart_preserves_source_payload_and_ownership(tmp_path):
    from tests.unit.test_legacy_chart import grid

    storage = tmp_path / "grid.cfb"
    write_ole(storage, {"Contents": grid()})
    payload = storage.read_bytes()
    path = document(tmp_path, payload)
    doc = openhanji.open(path, strict=True)
    (table,) = doc.tables
    assert table.semantic["storage_format"] == "legacyDataGrid"
    assert table.semantic["source_part"] == "BinData/BIN0001.ole/Contents"
    assert table.semantic["series"][0]["values"] == {"0": "3.5"}
    assert "category\t3.5" in doc.to_text()
    (resource,) = openhanji.load_resources(path, with_references=True)
    assert resource.payload == payload
    assert resource.references[0].source_ref == table.source_ref


def test_corrupt_legacy_grid_keeps_body_and_strict_error(tmp_path):
    from tests.unit.test_legacy_chart import grid

    storage = tmp_path / "grid.cfb"
    write_ole(storage, {"Contents": grid()[:-1]})
    path = document(tmp_path, storage.read_bytes())
    assert openhanji.open(path).to_text() == "before\nafter"
    with pytest.raises(CorruptedFileError, match="chart"):
        openhanji.open(path, strict=True)


@pytest.mark.parametrize(
    "limits",
    [
        {"max_part_bytes": 1},
        {"max_document_bytes": 1},
        {"max_parts": 0},
        {"max_depth": 2},
        {"max_elements": 2},
    ],
)
def test_nested_chart_limits_are_enforced(tmp_path, limits):
    options = dict(
        max_part_bytes=1000000,
        max_document_bytes=1000000,
        max_parts=10,
        max_depth=128,
        max_elements=10000,
        checkpoint=lambda: None,
    )
    options.update(limits)
    with pytest.raises(NotSupportedError):
        read_chart(chart_payload(tmp_path), **options)


def test_embedded_chart_dtd_is_rejected(tmp_path):
    path = document(tmp_path, chart_payload(tmp_path, "<!DOCTYPE chartSpace>" + CHART))
    with pytest.raises(NotSupportedError, match="DTD"):
        openhanji.open(path)


def test_chart_xml_element_policy_reaches_native_parser(tmp_path):
    path = document(tmp_path, chart_payload(tmp_path))
    with pytest.raises(NotSupportedError, match="element limit"):
        openhanji.open(
            path,
            options=openhanji.ParseOptions(
                limits=openhanji.ResourceLimits(xml_elements=2)
            ),
        )
    assert HwpParser().parse(path).tables


@pytest.mark.parametrize("callback_error", [False, True])
def test_native_chart_cancellation_closes_both_containers_and_allows_reuse(
    tmp_path, monkeypatch, callback_error
):
    import olefile

    from openhanji.exceptions import ExtractionCancelledError
    from openhanji.parsers import hwp_charts

    path = document(tmp_path, chart_payload(tmp_path))
    opened = []
    constructor = olefile.OleFileIO
    extract = hwp_charts.extract_chart
    visited = 0
    error = CorruptedFileError("application cancellation callback")

    def capture(*args, **kwargs):
        storage = constructor(*args, **kwargs)
        opened.append(storage)
        return storage

    def track(root, *, checkpoint):
        def counted():
            nonlocal visited
            visited += 1
            checkpoint()

        return extract(root, checkpoint=counted)

    def cancelled():
        if visited >= 10:
            if callback_error:
                raise error
            return True
        return False

    monkeypatch.setattr(olefile, "OleFileIO", capture)
    monkeypatch.setattr(hwp_charts, "extract_chart", track)
    parser = HwpParser()
    parser.cancelled = cancelled
    expected = CorruptedFileError if callback_error else ExtractionCancelledError
    with pytest.raises(expected) as caught:
        parser.parse(path)
    if callback_error:
        assert caught.value is error
    assert visited == 10
    assert len(opened) == 2
    assert all(storage.fp is None or storage.fp.closed for storage in opened)
    parser.cancelled = None
    plain = make_hwp(tmp_path / "plain.hwp", body={0: paragraph("plain")})
    assert parser.parse(plain).to_text() == "plain"


def test_chart_generated_table_is_included_in_xml_element_budget(tmp_path):
    path = document(tmp_path, chart_payload(tmp_path))
    with pytest.raises(NotSupportedError, match="expansion element limit"):
        openhanji.open(
            path,
            options=openhanji.ParseOptions(
                limits=openhanji.ResourceLimits(xml_elements=30)
            ),
        )


def test_embedded_ole_length_prefix_is_validated(tmp_path):
    payload = chart_payload(tmp_path)
    path = document(tmp_path, struct.pack("<I", len(payload)) + payload[4:])
    doc = openhanji.open(path)
    assert doc.to_text() == "before\nafter" and doc.report.status == "partial"
    with pytest.raises(CorruptedFileError, match="OLE payload length"):
        openhanji.open(path, strict=True)


def test_direct_cfb_chart_payload_does_not_require_length_wrapper(tmp_path):
    path = document(tmp_path, chart_payload(tmp_path)[4:])
    assert (
        openhanji.open(path, strict=True).tables[0].semantic["chart_type"]
        == "scatterChart"
    )


def test_native_chart_workbook_reference_count_is_bounded(tmp_path, monkeypatch):
    from openhanji.parsers import hwp_charts

    monkeypatch.setattr(hwp_charts, "MAX_CHART_POINTS", 2)
    xml = CHART.replace(
        "</chartSpace>", '<externalData id="r1"/>' * 3 + "</chartSpace>"
    )
    path = document(tmp_path, chart_payload(tmp_path, xml))
    with pytest.raises(NotSupportedError, match="workbook reference count"):
        openhanji.open(path)


@pytest.mark.parametrize("value", ["A" * 20, "\U0001f642" * 9])
def test_native_chart_cells_obey_utf16_text_unit_limit(tmp_path, value):
    path = document(
        tmp_path, chart_payload(tmp_path, CHART.replace("<v>2</v>", f"<v>{value}</v>"))
    )
    with pytest.raises(NotSupportedError, match="Embedded chart text unit limit"):
        openhanji.open(
            path,
            options=openhanji.ParseOptions(
                limits=openhanji.ResourceLimits(text_units=16)
            ),
        )
