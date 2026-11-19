import struct

import pytest

from openhanji.exceptions import CorruptedFileError, NotSupportedError
from openhanji.parsers.legacy_chart import read_legacy_grid


def grid(values=None, rows=2, cols=2):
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
        + bytes(2)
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


def test_legacy_data_grid_keeps_series_categories_and_finite_values():
    result = read_legacy_grid(grid(), max_points=100, checkpoint=lambda: None)
    assert result["storage_format"] == "legacyDataGrid"
    assert result["chart_type"] == "" and result["chart_types"] == []
    assert result["series"][0]["name"] == "series"
    assert result["series"][0]["categories"] == {0: "category"}
    assert result["series"][0]["values"] == {0: "3.5"}
    assert result["source_part"] == "Contents"


@pytest.mark.parametrize("value", [float("nan"), float("inf")])
def test_legacy_grid_rejects_nonfinite_values(value):
    with pytest.raises(CorruptedFileError):
        read_legacy_grid(
            grid([None, "s", "c", value]), max_points=100, checkpoint=lambda: None
        )


def test_legacy_grid_checks_dimensions_before_allocation():
    with pytest.raises(NotSupportedError):
        read_legacy_grid(
            grid(rows=65535, cols=65535), max_points=100, checkpoint=lambda: None
        )


def test_legacy_grid_truncation_and_unknown_storage_are_distinct():
    assert (
        read_legacy_grid(b"unrelated", max_points=100, checkpoint=lambda: None) is None
    )
    with pytest.raises(CorruptedFileError):
        read_legacy_grid(grid()[:-1], max_points=100, checkpoint=lambda: None)


def test_legacy_grid_checkpoint_error_identity():
    error = RuntimeError("cancel")

    def stop():
        raise error

    with pytest.raises(RuntimeError) as exc:
        read_legacy_grid(grid(), max_points=100, checkpoint=stop)
    assert exc.value is error
