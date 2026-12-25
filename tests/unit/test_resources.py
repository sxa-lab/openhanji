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


def test_hwpx_resource_references_preserve_occurrences_after_payload_dedup(tmp_path):
    path = hwpx(
        tmp_path,
        {"BinData/image.png": PNG, "BinData/object.bin": PNG},
        '<item id="image" href="../BinData/image.png" media-type="image/png"/>'
        '<item id="object" href="../BinData/object.bin" '
        'media-type="application/octet-stream"/>',
    )
    with zipfile.ZipFile(path) as archive:
        entries = {name: archive.read(name) for name in archive.namelist()}
    entries["Contents/section0.xml"] = (
        b'<sec><p><run><pic><img binaryItemIDRef="image"/></pic>'
        b'<pic><img binaryItemIDRef="image"/></pic>'
        b'<ole binaryItemIDRef="object"/></run></p></sec>'
    )
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    (resource,) = load_resources(path, with_references=True)
    assert resource.payload == PNG
    assert resource.source_paths == ("BinData/image.png", "BinData/object.bin")
    assert [r.object_type for r in resource.references] == ["pic", "pic", "ole"]
    assert [r.source_ref for r in resource.references] == [
        "/sec/p[0]/run[0]/pic[0]",
        "/sec/p[0]/run[0]/pic[1]",
        "/sec/p[0]/run[0]/ole[2]",
    ]
    assert all(r.source_path == "Contents/section0.xml" for r in resource.references)
    assert load_resources(path)[0].references == ()


def test_hwp_unindexed_streams_require_a_declared_resource(tmp_path):
    assets = {"BinData/BIN0001.png": b"unknown", "BinData/BIN0002.jpg": b"unknown"}
    path = make_hwp(tmp_path / "unindexed.hwp", assets=assets)
    with pytest.raises(CorruptedFileError, match="Unindexed HWP resource"):
        load_resources(path)

    assets["BinData/BIN0002.png"] = raw_deflate(PNG)
    path = make_hwp(
        tmp_path / "mixed.hwp", docinfo=bindata(storage_id=2), assets=assets
    )
    with pytest.warns(RuntimeWarning, match="2 unindexed") as issues:
        (resource,) = load_resources(path)
    assert len(issues) == 1
    assert resource.source_paths == ("BinData/BIN0002.png",)
    assert resource.payload == PNG


def test_hwp_picture_resource_reference_matches_source_record(tmp_path):
    from tests.helpers.hwp_fixtures import anchor, picture

    path = make_hwp(
        tmp_path / "picture.hwp",
        body={0: paragraph(anchor("gso ") + b"\r\0") + picture()},
        docinfo=bindata(),
        assets={"BinData/BIN0001.png": raw_deflate(PNG)},
    )
    (resource,) = load_resources(path, with_references=True)
    assert len(resource.references) == 1
    reference = resource.references[0]
    assert reference.source_path == "BodyText/Section0"
    assert reference.object_type == "picture"
    assert reference.reference_id == "1"
    assert "tag 85" in reference.source_ref
    import openhanji

    assert reference.source_ref == next(openhanji.open(path).iter_images()).source_ref


@pytest.mark.parametrize("duplicate", [False, True])
def test_resource_references_reject_missing_or_ambiguous_manifest_ids(
    tmp_path, duplicate
):
    manifest = '<item id="x" href="../BinData/a" media-type="image/png"/>'
    if duplicate:
        manifest += '<item id="x" href="../BinData/b" media-type="image/png"/>'
    path = hwpx(tmp_path, {"BinData/a": PNG, "BinData/b": PNG}, manifest)
    with zipfile.ZipFile(path) as archive:
        entries = {name: archive.read(name) for name in archive.namelist()}
    reference = "x" if duplicate else "absent"
    entries["Contents/section0.xml"] = (
        f'<sec><pic><img binaryItemIDRef="{reference}"/></pic></sec>'
    ).encode()
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    assert load_resources(path)[0].payload == PNG
    with pytest.raises(CorruptedFileError, match="missing or ambiguous"):
        load_resources(path, with_references=True)


def test_resource_reference_count_has_a_document_limit(tmp_path):
    path = hwpx(tmp_path, {"BinData/image.png": PNG})
    with zipfile.ZipFile(path) as archive:
        entries = {name: archive.read(name) for name in archive.namelist()}
    entries["Contents/section0.xml"] = (
        "<sec>" + '<pic><img binaryItemIDRef="image"/></pic>' * 3 + "</sec>"
    ).encode()
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    with pytest.raises(NotSupportedError, match="reference count"):
        load_resources(path, with_references=True, limits=ResourceLimits(records=2))


def test_reference_order_follows_package_spine_across_deduplicated_paths(tmp_path):
    path = tmp_path / "spine.hwpx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "Contents/content.hpf",
            "<package><manifest>"
            '<item id="zero" href="section0.xml"/>'
            '<item id="one" href="section1.xml"/>'
            '<item id="a" href="../BinData/a" media-type="image/png"/>'
            '<item id="b" href="../BinData/b" media-type="image/png"/>'
            '</manifest><spine><itemref idref="one"/><itemref idref="zero"/>'
            "</spine></package>",
        )
        archive.writestr(
            "Contents/section0.xml", '<sec><pic><img binaryItemIDRef="a"/></pic></sec>'
        )
        archive.writestr(
            "Contents/section1.xml", '<sec><pic><img binaryItemIDRef="b"/></pic></sec>'
        )
        archive.writestr("BinData/a", PNG)
        archive.writestr("BinData/b", PNG)
    (resource,) = load_resources(path, with_references=True)
    assert [r.reference_id for r in resource.references] == ["b", "a"]
    assert [r.source_path for r in resource.references] == [
        "Contents/section1.xml",
        "Contents/section0.xml",
    ]


def test_reference_scan_is_optional_and_rejects_malformed_sections(tmp_path):
    path = hwpx(tmp_path, {"BinData/a": PNG})
    with zipfile.ZipFile(path) as archive:
        entries = {name: archive.read(name) for name in archive.namelist()}
    entries["Contents/section0.xml"] = b"<sec>"
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    assert load_resources(path)[0].payload == PNG
    with pytest.raises(CorruptedFileError):
        load_resources(path, with_references=True)


@pytest.mark.parametrize("reference", [1, 0, 2])
def test_hwp_ole_resource_reference_uses_its_own_record_layout(tmp_path, reference):
    import struct

    from tests.helpers.hwp_fixtures import record

    payload = struct.pack("<IiiH", 1, 7200, 0x000A0000, reference) + bytes(16)
    path = make_hwp(
        tmp_path / "embedded.hwp",
        body={0: paragraph("body") + record(84, payload)},
        docinfo=bindata(extension="ole"),
        assets={"BinData/BIN0001.ole": raw_deflate(OLE)},
    )
    if reference != 1:
        with pytest.raises(CorruptedFileError, match="missing BinData reference"):
            load_resources(path, with_references=True)
        assert load_resources(path)[0].payload == OLE
        return
    (resource,) = load_resources(path, with_references=True)
    assert resource.payload == OLE
    (occurrence,) = resource.references
    assert occurrence.object_type == "ole" and occurrence.reference_id == "1"
    assert occurrence.source_path == "BodyText/Section0"
    assert "tag 84" in occurrence.source_ref


def test_hwp_truncated_ole_reference_is_explicit(tmp_path):
    from tests.helpers.hwp_fixtures import record

    path = make_hwp(
        tmp_path / "truncated.hwp",
        body={0: paragraph("body") + record(84, bytes(13))},
    )
    with pytest.raises(CorruptedFileError, match="truncated ole reference"):
        load_resources(path, with_references=True)


def test_hwp_resource_occurrences_follow_numeric_section_order(tmp_path):
    import openhanji
    from tests.helpers.hwp_fixtures import anchor, picture

    content = paragraph(anchor("gso ") + b"\r\0") + picture()
    path = make_hwp(
        tmp_path / "sections.hwp",
        body={10: content, 2: content, 0: content},
        docinfo=bindata(),
        assets={"BinData/BIN0001.png": raw_deflate(PNG)},
    )
    (resource,) = load_resources(path, with_references=True)
    assert [r.source_path for r in resource.references] == [
        "BodyText/Section0",
        "BodyText/Section2",
        "BodyText/Section10",
    ]
    assert [r.source_ref for r in resource.references] == [
        image.source_ref for image in openhanji.open(path).iter_images()
    ]
    assert [r.source_order for r in resource.references] == sorted(
        r.source_order for r in resource.references
    )


def test_hwp_resource_references_reject_duplicate_numeric_sections(tmp_path):
    path = make_hwp(
        tmp_path / "duplicate-sections.hwp",
        body={0: paragraph("first"), "00": paragraph("duplicate")},
    )
    assert load_resources(path) == []
    with pytest.raises(
        CorruptedFileError, match="Duplicate HWP resource section numbers"
    ):
        load_resources(path, with_references=True)


def test_hwplib_length_footer_preserves_document_image_bytes_and_references(tmp_path):
    import struct
    import zlib

    import olefile

    import openhanji
    from tests.helpers.hwp_fixtures import anchor, picture, write_ole

    path = make_hwp(
        tmp_path / "length-footer.hwp",
        body={0: paragraph(anchor("gso ") + b"\r\0") + picture()},
        docinfo=bindata(),
        assets={"BinData/BIN0001.png": raw_deflate(PNG)},
    )
    with olefile.OleFileIO(path) as original:
        streams = {
            "/".join(parts): original.openstream(parts).read()
            for parts in original.listdir()
        }
    for name in ["DocInfo", "BodyText/Section0", "BinData/BIN0001.png"]:
        data = zlib.decompress(streams[name], -15)
        streams[name] += struct.pack("<II", 0, len(data))
    write_ole(path, streams)
    original_bytes = path.read_bytes()
    doc = openhanji.open(path, with_images=True)
    (image,) = list(doc.iter_images())
    assert image.data == PNG
    (resource,) = load_resources(path, with_references=True)
    assert (
        resource.payload == PNG
        and resource.references[0].source_ref == image.source_ref
    )
    assert doc.to_json(schema_version=2) and path.read_bytes() == original_bytes
