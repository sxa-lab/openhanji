"""Unsupported revision views retain inspectable source without duplicating text."""
import zipfile

import pytest

from openhanji.exceptions import UnknownRecordError
from openhanji.parsers.hwpx import HwpxParser


def load(tmp_path, content, strict=False):
    path = tmp_path / 'annotations.hwpx'
    with zipfile.ZipFile(path, 'w') as archive:
        archive.writestr(
            'Contents/section0.xml', '<sec><p><run>' + content + '</run></p></sec>'
        )
        archive.writestr(
            'Contents/header.xml',
            '<head><memoProperties><memoPr id="1"/></memoProperties></head>',
        )
    return HwpxParser(strict=strict).parse(path)


@pytest.mark.parametrize('tag', ['trackChange', 'trackChangeBegin', 'trackChangeEnd',
                                 'insertBegin', 'insertEnd', 'deleteBegin', 'deleteEnd',
                                 'memo', 'comment', 'ole', 'video', 'chart'])
def test_unsupported_content_retains_annotation_and_diagnostic(tmp_path, tag):
    doc = load(tmp_path, f'<{tag} id="source-id" author="Writer"/><t>display</t>')
    item = doc.sections[0].annotations[0]
    assert item['element_type'] == tag
    assert item['attributes'] == {'id': 'source-id', 'author': 'Writer'}
    assert item['source'] == 'Contents/section0.xml'
    assert item['source_ref'] == f'/sec/p[0]/run[0]/{tag}[0]'
    assert 'source-id' in item['xml']
    assert 'openhanji' not in item['xml']
    assert doc.to_text().count('display') == 1
    assert doc.report.status == 'partial'
    with pytest.raises(UnknownRecordError):
        load(tmp_path, f'<{tag}/>', strict=True)


def test_nested_comment_source_text_retained_without_duplicate_body(tmp_path):
    doc = load(
        tmp_path,
        '<comment id="7"><p><run><t>comment text</t></run></p></comment><t>body</t>',
    )
    assert 'comment text' in doc.sections[0].annotations[0]['xml']
    assert doc.to_text().count('comment text') <= 1
    assert doc.to_text().count('body') == 1


def test_style_configuration_and_shape_description_are_not_revisions(tmp_path):
    doc = load(
        tmp_path, '<shapeComment>description</shapeComment><t>body</t>', strict=True
    )
    assert doc.sections[0].annotations == []
    assert doc.report.status == 'complete'
