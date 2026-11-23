import json
import xml.etree.ElementTree as ET

import pytest

from openhanji.converters.charts import chart_to_table
from openhanji.document import Chart
from openhanji.exceptions import CorruptedFileError, NotSupportedError
from openhanji.parsers import hwpx_charts
from openhanji.parsers.hwpx_charts import extract_chart


def chart(series, kind="scatterChart"):
    return ET.fromstring(
        f"<chartSpace><chart><title><t>Measurements</t></title>"
        f"<plotArea><{kind}><ser>{series}</ser></{kind}>"
        "</plotArea></chart></chartSpace>"
    )


def cache(role, points):
    return (
        f"<{role}><numRef><f>Sheet1!A1:A5</f><numCache>"
        + "".join(f'<pt idx="{idx}"><v>{value}</v></pt>' for idx, value in points)
        + f"</numCache></numRef></{role}>"
    )


def test_scatter_sparse_identity_and_formula_retained():
    root = chart(
        "<tx><v>Sample</v></tx>"
        + cache("xVal", [(2, "10"), (8, "20")])
        + cache("yVal", [(8, "30")])
    )
    data = extract_chart(root)
    assert data["title"] == "Measurements"
    assert data["chart_type"] == "scatterChart"
    assert data["series"][0]["x"] == {2: "10", 8: "20"}
    assert data["series"][0]["formulas"]["x"] == ["Sheet1!A1:A5"]
    table = chart_to_table(Chart(data=extract_chart(root)))
    assert table.repeat_header is True
    assert json.loads(json.dumps(table.semantic))["series"][0]["x"] == {
        "2": "10",
        "8": "20",
    }
    rows = [[cell.text for cell in row.cells] for row in table.rows]
    assert rows[1][-2:] == ["10", ""]
    assert rows[2][-2:] == ["20", "30"]


def test_bubble_cache_retained():
    root = chart(
        cache("xVal", [(0, "1")])
        + cache("yVal", [(0, "2")])
        + cache("bubbleSize", [(0, "3")]),
        "bubbleChart",
    )
    assert extract_chart(root)["series"][0]["bubble"] == {0: "3"}
    assert [
        cell.text
        for cell in chart_to_table(Chart(data=extract_chart(root))).rows[-1].cells
    ][-3:] == ["1", "2", "3"]


def test_multilevel_categories_keep_xml_order_and_sparse_ids():
    root = chart(
        "<cat><multiLvlStrRef><f>Sheet!A1:B4</f><multiLvlStrCache>"
        '<lvl><pt idx="3"><v>Leaf</v></pt></lvl>'
        '<lvl><pt idx="3"><v>Parent</v></pt></lvl>'
        "</multiLvlStrCache></multiLvlStrRef></cat>" + cache("val", [(3, "9")]),
        "barChart",
    )
    item = extract_chart(root)["series"][0]
    assert item["category_levels"] == [{3: "Leaf"}, {3: "Parent"}]
    assert item["categories"] == {3: "Leaf / Parent"}
    assert chart_to_table(Chart(data=extract_chart(root))) is not None


@pytest.mark.parametrize("points", [[(1, "a"), (1, "b")], [(-1, "a")], [("bad", "a")]])
def test_bad_indexes_fail(points):
    with pytest.raises(CorruptedFileError):
        extract_chart(chart(cache("xVal", points)))


def test_point_budget(monkeypatch):
    monkeypatch.setattr(hwpx_charts, "MAX_CHART_POINTS", 2)
    with pytest.raises(NotSupportedError, match="point limit"):
        extract_chart(
            chart(cache("xVal", [(1, "1"), (2, "2")]) + cache("yVal", [(1, "3")]))
        )


def test_missing_cache_explicit_without_formula_evaluation():
    root = chart("<xVal><numRef><f>1+2</f></numRef></xVal>" + cache("yVal", [(0, "9")]))
    data = extract_chart(root)
    assert data["supported"] is False
    assert data["unsupported_reasons"] == ["Series 1: missing x cache"]
    assert data["series"][0]["x"] == {}
    assert data["series"][0]["formulas"]["x"] == ["1+2"]
    assert chart_to_table(Chart(data=extract_chart(root))) is None


def test_bubble_without_size_is_explicitly_unsupported():
    root = chart(cache("xVal", [(0, "1")]) + cache("yVal", [(0, "2")]), "bubbleChart")
    assert extract_chart(root)["unsupported_reasons"] == [
        "Series 1: missing bubble cache"
    ]
    assert chart_to_table(Chart(data=extract_chart(root))) is None


@pytest.mark.parametrize(
    "target,status",
    [
        ("../Data/book.xlsx", "resolved"),
        ("/Data/book.xlsx", "resolved"),
        ("../../../outside.xlsx", "invalid"),
        ("https://example.invalid/book.xlsx", "invalid"),
        ("http://[invalid/book.xlsx", "invalid"),
        ("../Data/absent.xlsx", "missing"),
    ],
)
def test_workbook_relationships_resolve_only_internal_existing_parts(target, status):
    from openhanji.parsers.hwpx_charts import workbook_sources

    root = ET.fromstring(
        '<chartSpace xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<externalData r:id="r1"/></chartSpace>'
    )
    relation_part = "Chart/_rels/chart.xml.rels"
    relation = ET.fromstring(
        '<Relationships><Relationship Id="r1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/'
        'relationships/package" '
        f'Target="{target}"/></Relationships>'
    )

    def read_xml(part):
        assert part == relation_part
        return relation

    (source,) = workbook_sources(
        root, "Chart/chart.xml", {relation_part, "Data/book.xlsx"}, read_xml
    )
    assert source["status"] == status
    if status == "resolved":
        assert source["part"] == "Data/book.xlsx"
    else:
        assert "part" not in source


def test_external_workbook_relationship_is_never_opened():
    from openhanji.parsers.hwpx_charts import workbook_sources

    root = ET.fromstring('<chartSpace><externalData id="r1"/></chartSpace>')
    relation_part = "Chart/_rels/chart.xml.rels"
    calls = []

    def read_xml(part):
        calls.append(part)
        assert part == relation_part
        return ET.fromstring(
            '<Relationships><Relationship Id="r1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/'
            'relationships/package" '
            'TargetMode="External" Target="https://example.invalid/book.xlsx"/></Relationships>'
        )

    (source,) = workbook_sources(root, "Chart/chart.xml", {relation_part}, read_xml)
    assert source["status"] == "external" and "part" not in source
    assert calls == [relation_part]


def test_duplicate_workbook_relationship_ids_are_not_arbitrarily_selected():
    from openhanji.parsers.hwpx_charts import workbook_sources

    root = ET.fromstring('<chartSpace><externalData id="r1"/></chartSpace>')
    part = "Chart/_rels/chart.xml.rels"
    (source,) = workbook_sources(
        root,
        "Chart/chart.xml",
        {part},
        lambda _: ET.fromstring(
            '<Relationships><Relationship Id="r1" Target="a"/>'
            '<Relationship Id="r1" Target="b"/></Relationships>'
        ),
    )
    assert source["status"] == "ambiguous" and source["candidate_count"] == 2
    assert "part" not in source


def test_chart_extraction_checkpoint_preserves_application_exception_identity():
    error = ValueError("application callback")
    calls = 0

    def checkpoint():
        nonlocal calls
        calls += 1
        if calls == 20:
            raise error

    root = chart(cache("xVal", [(i, str(i)) for i in range(1000)]))
    before = ET.tostring(root)
    with pytest.raises(ValueError) as caught:
        extract_chart(root, checkpoint=checkpoint)
    assert caught.value is error
    assert ET.tostring(root) == before


@pytest.mark.parametrize(
    "identifier,relationship,status",
    [
        ("", "", "invalid"),
        ("absent", "", "missing"),
        (
            "r1",
            '<Relationship Id="r1" Type="hyperlink" Target="book.xlsx"/>',
            "invalid",
        ),
        ("r1", "<Relationship", "malformed"),
    ],
)
def test_workbook_relationship_failures_preserve_unresolved_identity(
    identifier, relationship, status
):
    part = "Chart/_rels/chart.xml.rels"
    root = ET.fromstring(f'<chartSpace><externalData id="{identifier}"/></chartSpace>')
    sources = hwpx_charts.workbook_sources(
        root,
        "Chart/chart.xml",
        {part, "Chart/book.xlsx"},
        lambda _: ET.fromstring(f"<Relationships>{relationship}</Relationships>"),
    )
    assert sources[0]["status"] == status
    assert sources[0]["relationship_id"] == identifier
    assert "part" not in sources[0]


def test_chart_conversion_checks_element_budget_before_constructing_rows(monkeypatch):
    root = chart(cache("xVal", [(0, "1")]) + cache("yVal", [(0, "2")]))
    before = ET.tostring(root)
    created = 0
    from openhanji.converters import charts

    original = charts.Row

    def track(*args, **kwargs):
        nonlocal created
        created += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(charts, "Row", track)
    with pytest.raises(NotSupportedError, match="expansion element limit"):
        chart_to_table(Chart(data=extract_chart(root)), max_elements=1)
    assert created == 0 and ET.tostring(root) == before
