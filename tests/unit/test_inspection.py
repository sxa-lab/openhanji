import io
import json
import zipfile

import pytest

from openhanji.exceptions import CorruptedFileError, NotSupportedError
from openhanji.inspection import inspect_document
from tests.helpers.hwp_fixtures import make_hwp, paragraph


def test_inventory_contains_no_document_text(tmp_path):
    path = make_hwp(tmp_path / "a.hwp", body={0: paragraph("PRIVATE BODY CONTENT\r")})
    result = inspect_document(path)
    assert result["format"] == "hwp"
    assert result["version"] == "5.0.3.2"
    assert result["features"]["sections"] == 1
    assert "records" not in result
    assert "PRIVATE BODY CONTENT" not in json.dumps(result)
    detailed = inspect_document(path.read_bytes(), include_records=True)
    assert [r["tag"] for r in detailed["records"]] == [66, 67]
    assert detailed["records"][0]["offset"] == 0
    assert "PRIVATE BODY CONTENT" not in json.dumps(detailed)


def test_protected_header_is_inspectable(tmp_path):
    path = make_hwp(tmp_path / "a.hwp", flags=2)
    assert inspect_document(path)["protection"]["password"]
    with pytest.raises(NotSupportedError):
        inspect_document(path, include_records=True)


def test_record_inventory_validates_framing(tmp_path):
    path = make_hwp(tmp_path / "a.hwp", body={0: b"bad"})
    inspect_document(path)
    with pytest.raises(CorruptedFileError):
        inspect_document(path, include_records=True)


def test_zip_inventory_leaves_borrowed_stream_open():
    source = io.BytesIO()
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("Contents/section0.xml", "<section>SECRET TEXT</section>")
    source.seek(7)
    result = inspect_document(source)
    assert result["format"] == "hwpx"
    assert result["features"]["sections"] == 1
    assert "SECRET TEXT" not in json.dumps(result)
    assert source.tell() == 7 and not source.closed


def test_corrupt_ole_is_typed_error():
    with pytest.raises(CorruptedFileError):
        inspect_document(bytes.fromhex("d0cf11e0a1b11ae1") + bytes(100))


def test_inspection_input_budget(tmp_path):
    path = make_hwp(tmp_path / "a.hwp")
    with pytest.raises(CorruptedFileError, match="max_input_bytes"):
        inspect_document(path, max_input_bytes=10)
