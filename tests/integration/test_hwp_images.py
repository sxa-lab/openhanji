import base64

import pytest

import openhanji
from tests.helpers.hwp_fixtures import (
    anchor,
    bindata,
    make_hwp,
    paragraph,
    picture,
    raw_deflate,
    table,
)

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADUlEQVQIHWP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC"
)


@pytest.mark.parametrize("document_compressed", [False, True])
@pytest.mark.parametrize("asset_compression", [0, 16, 32])
def test_picture_reference_compression_and_exports(
    tmp_path, document_compressed, asset_compression
):
    compress = asset_compression == 16 or (
        asset_compression == 0 and document_compressed
    )
    asset = raw_deflate(PNG) if compress else PNG
    body = (
        paragraph(
            "left".encode("utf-16le") + anchor("gso ") + "right\r".encode("utf-16le")
        )
        + picture()
    )
    p = make_hwp(
        tmp_path / "a.hwp",
        body={0: body},
        compressed=document_compressed,
        docinfo=bindata(compression=asset_compression),
        assets={"BinData/BIN0001.png": asset},
    )
    default = openhanji.open(p, strict=True)
    assert default.images[0].data is None
    assert default.images[0].width == 7200 and default.images[0].height == 3600
    doc = openhanji.open(p, with_images=True, strict=True)
    assert doc.images[0].data == PNG and doc.images[0].format == "png"
    assert "data:image/png;base64," in doc.to_markdown()
    assert [p.text for p in doc.paragraphs] == ["left", "right"]


def test_no_asset_reads_by_default_and_nested_unique_occurrences(tmp_path, monkeypatch):
    body = (
        paragraph(anchor("gso ") + anchor("tbl ") + "\r".encode("utf-16le"))
        + picture()
        + table(
            [
                (
                    0,
                    0,
                    1,
                    1,
                    paragraph(anchor("gso ") + "\r".encode("utf-16le"), 2)
                    + picture(level=3),
                )
            ],
            1,
            1,
        )
    )
    p = make_hwp(
        tmp_path / "a.hwp",
        body={0: body},
        docinfo=bindata(),
        assets={"BinData/BIN0001.png": b"bad"},
    )
    import olefile

    original = olefile.OleFileIO.openstream

    def guarded(self, name):
        assert not str(name).casefold().startswith("bindata")
        return original(self, name)

    monkeypatch.setattr(olefile.OleFileIO, "openstream", guarded)
    doc = openhanji.open(p, strict=True)
    assert doc.images[0].image_seq == 0
    assert doc.tables[0].rows[0].cells[0].images[0].image_seq == 1
    assert doc.to_markdown().count("image_0") >= 1 and "image_1" in doc.to_markdown()


def test_unsafe_format_does_not_reach_exporters(tmp_path, caplog):
    ext = 'png" onerror="bad'
    p = make_hwp(
        tmp_path / "a.hwp",
        docinfo=bindata(extension=ext),
        body={0: paragraph(anchor("gso ") + "\r".encode("utf-16le")) + picture()},
    )
    doc = openhanji.open(p)
    assert doc.images[0].format is None
    assert "onerror" not in doc.to_markdown()
    assert "unsupported image extension" in caplog.text


def test_missing_asset_warns_or_strict_error(tmp_path, caplog):
    p = make_hwp(
        tmp_path / "a.hwp",
        docinfo=bindata(),
        body={0: paragraph(anchor("gso ") + "\r".encode("utf-16le")) + picture()},
    )
    assert openhanji.open(p).images[0].data is None
    assert "missing embedded image" in caplog.text
    with pytest.raises(openhanji.UnknownRecordError):
        openhanji.open(p, strict=True)
