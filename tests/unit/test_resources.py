import hashlib
import zipfile

import pytest

from openhanji import Resource, ResourceLimits, load_resources
from openhanji.exceptions import CorruptedFileError, NotSupportedError
from tests.helpers.hwp_fixtures import bindata, make_hwp, paragraph, raw_deflate

PNG = b"\x89PNG\r\n\x1a\nsource image bytes"
OLE = bytes.fromhex("d0cf11e0a1b11ae1") + b"embedded object bytes"


def hwpx(tmp_path, resources, manifest=""):
    path = tmp_path / "resources.hwpx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("Contents/section0.xml", "<sec/>")
        archive.writestr(
            "Contents/content.hpf",
            "<package><manifest>" + manifest + "</manifest></package>",
        )
        for name, data in resources.items():
            archive.writestr(name, data)
    return path


@pytest.mark.parametrize("document_compressed", [False, True])
@pytest.mark.parametrize("compression", [0, 16, 32])
def test_hwp_source_bytes_and_compression_policy(
    tmp_path, document_compressed, compression
):
    compressed = compression == 16 or compression == 0 and document_compressed
    path = make_hwp(
        tmp_path / "a.hwp",
        body={0: paragraph("body")},
        compressed=document_compressed,
        docinfo=bindata(compression=compression),
        assets={"BinData/BIN0001.png": raw_deflate(PNG) if compressed else PNG},
    )
    (resource,) = load_resources(path)
    assert isinstance(resource, Resource)
    assert resource.payload == PNG
    assert resource.kind == "image"
    assert resource.resource_id == hashlib.sha256(PNG).hexdigest()


def test_hwpx_embedded_ole_dedup_and_sniffing(tmp_path):
    path = hwpx(
        tmp_path,
        {"BinData/one.png": OLE, "BinData/two.dat": OLE, "Attachments/photo.bin": PNG},
        '<item id="photo" href="../Attachments/photo.bin" media-type="image/png"/>',
    )
    resources = load_resources(path.read_bytes())
    assert len(resources) == 2
    embedded = next(resource for resource in resources if resource.kind == "embedded")
    assert embedded.payload == OLE and embedded.format == "ole"
    assert embedded.source_paths == ("BinData/one.png", "BinData/two.dat")
    assert (
        next(resource for resource in resources if resource.kind == "image").format
        == "png"
    )


def test_external_manifest_links_not_fetched_and_xml_not_extracted(tmp_path):
    path = hwpx(
        tmp_path,
        {"Contents/extra.xml": b"<source/>"},
        '<item id="external" href="https://example.invalid/payload" '
        'media-type="image/png"/>'
        '<item id="xml" href="extra.xml" media-type="application/xml"/>',
    )
    assert load_resources(path) == []


@pytest.mark.parametrize(
    "target", ["../../escape.bin", "/absolute.bin", "bad\\path.bin"]
)
def test_unsafe_manifest_paths_rejected(tmp_path, target):
    path = hwpx(
        tmp_path,
        {},
        f'<item id="x" href="{target}" media-type="application/octet-stream"/>',
    )
    with pytest.raises(CorruptedFileError, match="Unsafe resource path"):
        load_resources(path)


def test_missing_manifest_payload_not_silently_skipped(tmp_path):
    path = hwpx(
        tmp_path,
        {},
        '<item id="x" href="missing.bin" media-type="application/octet-stream"/>',
    )
    with pytest.raises(CorruptedFileError, match="Missing embedded resource"):
        load_resources(path)


def test_resource_policy_budgets(tmp_path):
    path = hwpx(tmp_path, {"BinData/a": b"a" * 1000})
    for policy in (
        ResourceLimits(part_bytes=999),
        ResourceLimits(document_bytes=999),
        ResourceLimits(parts=2),
    ):
        with pytest.raises(NotSupportedError):
            load_resources(path, limits=policy)
    with pytest.raises(CorruptedFileError, match="max_input_bytes"):
        load_resources(path, limits=ResourceLimits(input_bytes=1))


def test_bad_hwp_compressed_payload_not_silently_skipped(tmp_path):
    path = make_hwp(
        tmp_path / "bad.hwp",
        body={0: paragraph("body")},
        docinfo=bindata(compression=16),
        assets={"BinData/BIN0001.png": b"bad"},
    )
    with pytest.raises(CorruptedFileError, match="DEFLATE"):
        load_resources(path)


def test_hwp_linked_resource_never_fetched(tmp_path):
    import struct

    from tests.helpers.hwp_fixtures import record, string

    linked = record(
        18, struct.pack("<H", 0) + string("https://example.invalid/a") + string("../a")
    )
    path = make_hwp(tmp_path / "linked.hwp", docinfo=linked)
    assert load_resources(path) == []


def test_hwp_protection_flags_rejected(tmp_path):
    path = make_hwp(tmp_path / "protected.hwp", flags=2)
    with pytest.raises(NotSupportedError, match="Encrypted"):
        load_resources(path)


def test_hwpx_protection_manifest_rejected(tmp_path):
    from openhanji.exceptions import ProtectedDocumentError

    path = hwpx(tmp_path, {"BinData/a": b"data"})
    with zipfile.ZipFile(path, "a") as archive:
        archive.writestr(
            "META-INF/manifest.xml", "<manifest><encryption-data/></manifest>"
        )
    with pytest.raises(ProtectedDocumentError):
        load_resources(path)


def test_missing_input_keeps_file_not_found_error(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_resources(tmp_path / "absent.hwpx")
