from types import SimpleNamespace

from openhanji.document import Paragraph, ParagraphStyle, Run
from openhanji.parsers.hwp import Context, HwpParser


def test_native_heading_classification_uses_only_outline_metadata():
    context = Context.__new__(Context)
    context.parser = HwpParser()
    shape = SimpleNamespace(kind=0, level=1, align="LEFT")
    context.info = SimpleNamespace(
        paras=[shape], styles=[SimpleNamespace(name="Heading 1")]
    )
    paragraph = Paragraph(
        text="Large text", runs=[Run("Large text", bold=True, font_size=24)]
    )
    context.paragraph_style(paragraph, 0, 0, "source")
    assert paragraph.style == ParagraphStyle.BODY
    assert paragraph.style_name == "Heading 1"
    shape.kind = 1
    context.paragraph_style(paragraph, 0, 0, "source")
    assert paragraph.style == ParagraphStyle.HEADING2
