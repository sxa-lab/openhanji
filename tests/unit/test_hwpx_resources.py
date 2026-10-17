"""Requested HWPX images materialize inside the parser's archive lifetime."""
import zipfile

import pytest

from openhanji.exceptions import CorruptedFileError, NotSupportedError
from openhanji.parsers.hwpx import HwpxParser


def package(tmp_path, ref='custom', *, malformed_header=False):
    path = tmp_path / 'images.hwpx'
    with zipfile.ZipFile(path, 'w') as archive:
        archive.writestr('Contents/content.hpf', '<package><manifest>'
                         '<item id="custom" href="../BinData/image7.png"/>'
                         '</manifest></package>')
        archive.writestr('Contents/section0.xml', '<sec><p><run>'
                         f'<pic><img binaryItemIDRef="{ref}"/></pic>'
                         f'<pic><img binaryItemIDRef="{ref}"/></pic>'
                         '</run></p></sec>')
        archive.writestr('BinData/image7.png', b'image payload')
        archive.writestr('BinData/unused.png', b'unreferenced')
        if malformed_header:
            archive.writestr('Contents/header.xml', '<broken')
    return path


@pytest.mark.parametrize('enabled', [False, True])
def test_only_referenced_assets_read_once(tmp_path, monkeypatch, enabled):
    path = package(tmp_path)
    opened = []
    original = zipfile.ZipFile.open

    def tracked(archive, name, *args, **kwargs):
        opened.append(name)
        return original(archive, name, *args, **kwargs)

    monkeypatch.setattr(zipfile.ZipFile, 'open', tracked)
    doc = HwpxParser(with_images=enabled).parse(path)
    assert [name for name in opened if name.startswith('BinData/')] == (
        ['BinData/image7.png'] if enabled else []
    )
    images = list(doc.iter_images())
    assert len(images) == 2
    assert all(image.data == (b'image payload' if enabled else None) for image in images)
    assert doc.report.status == 'complete'


@pytest.mark.parametrize('ref', ['image7', '7', '007'])
def test_legacy_aliases(tmp_path, ref):
    doc = HwpxParser(with_images=True).parse(package(tmp_path, ref))
    assert next(doc.iter_images()).data == b'image payload'


def test_missing_reference_report_and_strict(tmp_path):
    path = package(tmp_path, 'absent')
    doc = HwpxParser(with_images=True).parse(path)
    assert doc.report.status == 'partial'
    assert doc.report.diagnostics[0].code == 'missing_image_resource'
    with pytest.raises(CorruptedFileError, match='Unresolved image reference'):
        HwpxParser(with_images=True, strict=True).parse(path)


def test_resource_read_bound_and_closed_archive(tmp_path):
    path = package(tmp_path)
    parser = HwpxParser(with_images=True)
    parser.max_part_bytes = 3
    with zipfile.ZipFile(path) as archive:
        resources = parser._index_bindata(archive, archive.namelist())
        with pytest.raises(NotSupportedError, match='byte limit'):
            resources['7']
    with pytest.raises(CorruptedFileError, match='closed'):
        resources['7']


def test_malformed_header_marks_partial(tmp_path):
    path = package(tmp_path, malformed_header=True)
    assert HwpxParser().parse(path).report.status == 'partial'
    with pytest.raises(CorruptedFileError, match='header.xml'):
        HwpxParser(strict=True).parse(path)


def test_missing_manifest_target_report_and_strict(tmp_path):
    path = package(tmp_path)
    for strict in (False, True):
        parser = HwpxParser(with_images=True, strict=strict)
        with zipfile.ZipFile(path) as archive:
            resources = parser._index_bindata(
                archive, archive.namelist(), {'missing': 'BinData/absent.png'}
            )
            if strict:
                with pytest.raises(CorruptedFileError, match='Could not read image'):
                    resources.get('missing')
            else:
                assert resources.get('missing') is None
                assert resources.get('missing') is None
            assert len(parser.report.diagnostics) == 1
            assert parser.report.diagnostics[0].code == 'image_resource_unavailable'
