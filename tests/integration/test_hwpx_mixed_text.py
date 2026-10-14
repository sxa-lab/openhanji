"""Synthetic regressions for mixed content inside HWPX text elements."""
import zipfile
import xml.etree.ElementTree as ET

import openhanji
from openhanji.parsers.hwpx import HwpxParser


def test_inline_text_preserves_children_and_tails(tmp_path):
    path = tmp_path / 'mixed.hwpx'
    xml = ('<hp:sec xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph">'
           '<hp:p><hp:run><hp:t>before<hp:lineBreak/>after<hp:fwSpace/>space'
           '<hp:nbSpace/>end</hp:t><hp:t><hp:lineBreak/>leading</hp:t>'
           '</hp:run></hp:p></hp:sec>')
    with zipfile.ZipFile(path, 'w') as archive:
        archive.writestr('Contents/section0.xml', xml)
    doc = openhanji.open(path)
    para = doc.paragraphs[0]
    assert para.text == 'before\nafter space end\nleading'
    assert para.text == ''.join(run.text for run in para.runs)


def test_control_collector_keeps_breaks_in_runs():
    elem = ET.fromstring('<run><t>before<lineBreak/>after<fwSpace/>end</t></run>')
    parts, runs = [], []
    HwpxParser()._collect_text(elem, parts, runs)
    assert ''.join(parts) == 'before\nafter end'
    assert ''.join(run.text for run in runs) == ''.join(parts)


def test_mixed_text_in_table_and_controls(tmp_path):
    path = tmp_path / 'contexts.hwpx'
    text = '<hp:t><hp:lineBreak/>한글<hp:tab/>English<hp:lineBreak/>끝</hp:t>'
    para = '<hp:p><hp:run>' + text + '</hp:run></hp:p>'
    xml = ('<hp:sec xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph">'
           '<hp:tbl><hp:tr><hp:tc>' + para + '</hp:tc></hp:tr></hp:tbl>'
           '<hp:p><hp:run><hp:drawText>' + para + '</hp:drawText>'
           '<hp:footnote>' + para + '</hp:footnote></hp:run></hp:p></hp:sec>')
    with zipfile.ZipFile(path, 'w') as archive:
        archive.writestr('Contents/section0.xml', xml)
    doc = openhanji.open(path)
    cell = doc.tables[0].rows[0].cells[0]
    assert cell.paragraphs[0].text == '\n한글 English\n끝'
    assert '한글 English\n끝' in doc.paragraphs[0].text
    assert '[footnote: 한글 English\n끝]' in doc.paragraphs[0].text
    for paragraph in [cell.paragraphs[0], *doc.paragraphs]:
        assert paragraph.text == ''.join(run.text for run in paragraph.runs)
    for output in (doc.to_text(), doc.to_markdown(), doc.to_json(mode='flat'),
                   doc.to_json(mode='structured')):
        assert 'English' in output
