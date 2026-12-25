import io
import zipfile

import pytest

import openhanji
from openhanji.inputs import input_path
from tests.helpers.hwp_fixtures import make_hwp, write_ole


def hwpx_bytes(section="Contents/section0.xml"):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr(
            section,
            '<hs:sec xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section" '
            'xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph">'
            "<hp:p><hp:run><hp:t>Hello</hp:t></hp:run></hp:p></hs:sec>",
        )
    return data.getvalue()


@pytest.mark.parametrize("name", ["Contents/Section0.xml", "Contents/section.xml"])
def test_manifestless_section_names(name):
    package = io.BytesIO(hwpx_bytes(name))
    with zipfile.ZipFile(package, "a") as archive:
        archive.writestr(
            "Other/intersection.xml", "<sec><p><run><t>other</t></run></p></sec>"
        )
    data = package.getvalue()
    assert openhanji.open(data).to_text() == "Hello"
    assert openhanji.inspect_document(data)["features"]["sections"] == 1
    with pytest.raises(openhanji.OpenHanjiError, match="Section 1"):
        openhanji.open(data, options=openhanji.ParseOptions(sections=(1,)))


@pytest.mark.parametrize("kind", ["hwp", "hwpx"])
def test_content_dispatch_and_streams(tmp_path, kind):
    data = make_hwp(tmp_path / "source").read_bytes() if kind == "hwp" else hwpx_bytes()
    path = tmp_path / ("wrong.hwpx" if kind == "hwp" else "wrong.hwp")
    path.write_bytes(data)
    for source in (path, str(path), data):
        assert "Hello" in openhanji.open(source).to_text()
    stream = io.BytesIO(data)
    stream.seek(7)
    assert "Hello" in openhanji.open(stream).to_text()
    assert stream.tell() == 7
    assert not stream.closed


def test_nonseekable_and_cleanup():
    class Nonseekable:
        def __init__(self):
            self.stream = io.BytesIO(hwpx_bytes())

        def read(self, size):
            return self.stream.read(min(size, 11))

    source = Nonseekable()
    assert "Hello" in openhanji.open(source).to_text()
    assert not source.stream.closed
    with input_path(hwpx_bytes(), 1024 * 1024) as path:
        assert path.exists()
    assert not path.exists()


@pytest.mark.parametrize("data", [b"", b"hello", b"HWP Document File V3.00\x1a"])
def test_unknown_and_legacy(data):
    with pytest.raises(openhanji.NotSupportedError):
        openhanji.open(data)


def test_arbitrary_containers(tmp_path):
    path = write_ole(tmp_path / "random.hwp", {"WordDocument": b"test"})
    with pytest.raises(openhanji.NotSupportedError):
        openhanji.open(path)
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("word/document.xml", "<doc/>")
    with pytest.raises(openhanji.NotSupportedError):
        openhanji.open(data.getvalue())


def test_limits_and_failure_restores_position(tmp_path):
    data = hwpx_bytes()
    path = tmp_path / "document"
    path.write_bytes(data)
    stream = io.BytesIO(data)
    stream.seek(5)
    for source in (data, path, stream):
        with pytest.raises(openhanji.CorruptedFileError, match="max_input_bytes"):
            openhanji.open(source, max_input_bytes=len(data) - 1)
    assert stream.tell() == 5
    assert not stream.closed
    assert openhanji.open(data, max_input_bytes=len(data)).sections
    bad = io.BytesIO(b"garbage")
    bad.seek(3)
    with pytest.raises(openhanji.NotSupportedError):
        openhanji.open(bad)
    assert bad.tell() == 3


@pytest.mark.parametrize("limit", [0, -1])
def test_invalid_limits(limit):
    with pytest.raises(ValueError):
        openhanji.open(b"", max_input_bytes=limit)


def test_text_stream_rejected():
    stream = io.StringIO("abc")
    stream.seek(1)
    with pytest.raises(TypeError, match="bytes"):
        openhanji.open(stream)
    assert stream.tell() == 1
    assert not stream.closed
