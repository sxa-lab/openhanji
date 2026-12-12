"""Regression tests: text after inline elements inside <hp:t>.

Hancom Office writes soft line breaks (Shift+Enter) and tabs *inside* <hp:t>
as mixed content, e.g. <hp:t>first<hp:lineBreak/>second</hp:t>. The text after
each inline element is that element's tail and must not be dropped.
"""

import openhanji
from openhanji.converters import to_markdown
from tests.integration.builders import make_hwpx, sec


def _para(inner: str) -> str:
    return (
        '<hp:p id="0" paraPrIDRef="0" styleIDRef="0">'
        f'<hp:run charPrIDRef="0">{inner}</hp:run></hp:p>'
    )


def _open_single(tmp_path, t_xml: str):
    path = make_hwpx(tmp_path, "doc.hwpx", sec(_para(t_xml)))
    return openhanji.open(path).paragraphs[0]


class DescribeInlineLineBreak:
    def it_keeps_text_after_line_breaks_inside_t(self, tmp_path):
        para = _open_single(
            tmp_path,
            "<hp:t>붙임 1. 개요<hp:lineBreak/>2. 사진<hp:lineBreak/>3. 일정</hp:t>",
        )
        assert para.text == "붙임 1. 개요\n2. 사진\n3. 일정"

    def it_keeps_text_after_tabs_inside_t(self, tmp_path):
        para = _open_single(tmp_path, "<hp:t>평균<hp:tab/>39.6℃</hp:t>")
        assert para.text == "평균 39.6℃"

    def it_keeps_text_after_unknown_inline_elements(self, tmp_path):
        para = _open_single(
            tmp_path,
            "<hp:t>앞<hp:markpenBegin/>형광펜<hp:markpenEnd/>뒤</hp:t>",
        )
        assert para.text == "앞형광펜뒤"

    def it_keeps_run_join_consistent(self, tmp_path):
        para = _open_single(tmp_path, "<hp:t>첫 줄<hp:lineBreak/>둘째 줄</hp:t>")
        assert "".join(run.text for run in para.runs) == para.text

    def it_keeps_text_in_table_cells(self, tmp_path):
        cell_para = _para("<hp:t>담당자 홍길동<hp:lineBreak/>044-000-0000</hp:t>")
        cell = (
            '<hp:tc><hp:cellAddr colAddr="0" rowAddr="0"/>'
            '<hp:cellSpan colSpan="1" rowSpan="1"/>'
            f"<hp:subList>{cell_para}</hp:subList></hp:tc>"
        )
        neighbor = (
            '<hp:tc><hp:cellAddr colAddr="1" rowAddr="0"/>'
            '<hp:cellSpan colSpan="1" rowSpan="1"/>'
            f"<hp:subList>{_para('<hp:t>옆 칸 내용</hp:t>')}</hp:subList></hp:tc>"
        )
        table = (
            f'<hp:tbl rowCnt="1" colCnt="2"><hp:tr>{cell}{neighbor}</hp:tr></hp:tbl>'
        )
        path = make_hwpx(tmp_path, "cell.hwpx", sec(_para(table)))
        doc = openhanji.open(path)
        assert [cell.text for cell in doc.tables[0].rows[0].cells] == [
            "담당자 홍길동\n044-000-0000",
            "옆 칸 내용",
        ]
        markdown = to_markdown(doc)
        assert "044-000-0000" in markdown
