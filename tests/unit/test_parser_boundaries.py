import io
import zipfile

import pytest

import openhanji
from openhanji.document import ParagraphStyle
from openhanji.options import ParseOptions


def document(style="title", outline="", heading_detection=None):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr(
            "Contents/header.xml",
            '<head><charPr id="a" height="2400"><bold/></charPr>'
            f'<style id="{style}" name="Heading 1"/></head>',
        )
        archive.writestr(
            "Contents/section0.xml",
            f'<sec><p styleIDRef="{style}" {outline}><run charPrIDRef="a">'
            "<t>Large text</t></run></p></sec>",
        )
    return openhanji.open(stream.getvalue(), heading_detection=heading_detection)


def test_default_headings_require_explicit_structure():
    assert ParseOptions().heading_detection == "structural"
    assert document().paragraphs[0].style == ParagraphStyle.BODY
    assert document(style="bullet-list").paragraphs[0].style == ParagraphStyle.BODY
    assert (
        document(outline='outlineLevel="2"').paragraphs[0].style
        == ParagraphStyle.HEADING2
    )


def test_auto_is_a_warned_structural_alias():
    with pytest.warns(DeprecationWarning, match="structural"):
        doc = document(heading_detection="auto")
    assert doc.paragraphs[0].style == ParagraphStyle.BODY
