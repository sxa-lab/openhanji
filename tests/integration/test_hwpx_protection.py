import zipfile

import pytest

import openhanji


@pytest.mark.parametrize("strict", [False, True])
def test_manifest_encryption_is_not_empty_success(tmp_path, strict):
    path = tmp_path / "protected.hwpx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "META-INF/manifest.xml",
            '<manifest xmlns="urn:test"><file-entry>'
            "<encryption-data/></file-entry></manifest>",
        )
        archive.writestr("Contents/section0.xml", b"encrypted payload")
    with pytest.raises(openhanji.ProtectedDocumentError, match="Encrypted HWPX"):
        openhanji.open(path, strict=strict)


def test_unencrypted_manifest_allows_blank_document(tmp_path):
    path = tmp_path / "blank.hwpx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("META-INF/manifest.xml", "<manifest/>")
        archive.writestr("Contents/section0.xml", "<sec/>")
    assert openhanji.open(path).to_text() == ""
