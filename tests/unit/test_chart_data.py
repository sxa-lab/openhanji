import json
import xml.etree.ElementTree as ET

import pytest

from openhanji.exceptions import CorruptedFileError, NotSupportedError
from openhanji.parsers import hwpx_charts
from openhanji.parsers.hwpx_charts import chart_table, extract_chart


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
    table = chart_table(root)
    assert table.get("repeatHeader") == "1"
    assert json.loads(table.get("chartData"))["series"][0]["x"] == {
        "2": "10",
        "8": "20",
    }
    rows = [[t.text or "" for t in row.iter("t")] for row in table]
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
    assert [t.text for t in chart_table(root)[-1].iter("t")][-3:] == ["1", "2", "3"]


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
    assert chart_table(root) is not None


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
    assert chart_table(root) is None


def test_bubble_without_size_is_explicitly_unsupported():
    root = chart(cache("xVal", [(0, "1")]) + cache("yVal", [(0, "2")]), "bubbleChart")
    assert extract_chart(root)["unsupported_reasons"] == [
        "Series 1: missing bubble cache"
    ]
    assert chart_table(root) is None
