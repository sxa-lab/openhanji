import pytest

from openhanji.exceptions import CorruptedFileError
from openhanji.parsers.hwp import HwpParser
from tests.helpers.hwp_fixtures import (
    anchor,
    control,
    make_hwp,
    paragraph,
    record,
    string,
)


def equation_file(tmp_path, payload, *, children=b""):
    body = paragraph(
        "before ".encode("utf-16le") + anchor("eqed") + " after\r".encode("utf-16le")
    )
    body += record(71, control("eqed") + bytes(36), 1)
    body += record(88, payload, 2) + children
    return make_hwp(tmp_path / "equation.hwp", body={0: body})


@pytest.mark.parametrize(
    "tail",
    [
        b"",
        bytes(2),
        bytes(4),
        bytes(4) + string("Equation Version 60"),
        bytes(4) + string("Equation Version 60") + string("HYhwpEQ"),
    ],
)
def test_equation_preserves_exact_script_and_source(tmp_path, tail):
    script = "  {a + b} over {c}  \n한글"
    path = equation_file(tmp_path, bytes(4) + string(script) + bytes(8) + tail)
    doc = HwpParser(strict=True).parse(path)
    assert doc.to_text() == f"before [수식: {script}] after"
    runs = doc.paragraphs[0].runs
    assert len(runs) == 3
    assert runs[1].semantic["expression"] == script
    assert runs[1].semantic["type"] == "equation"
    assert runs[1].semantic["language"] == "hwp-script"
    assert "tag 88" in runs[1].semantic["source"]
    assert script in doc.to_markdown()


@pytest.mark.parametrize(
    "payload",
    [
        bytes(3),
        bytes(5),
        bytes(6),
        bytes(13),
        bytes(15),
        bytes(17),
        bytes(18) + b"\x02\x00A\x00",
    ],
)
def test_truncated_equation_fields_rejected(tmp_path, payload):
    with pytest.raises(CorruptedFileError):
        HwpParser().parse(equation_file(tmp_path, payload))


def test_duplicate_equation_definition_rejected(tmp_path):
    with pytest.raises(CorruptedFileError, match="exactly one"):
        HwpParser().parse(
            equation_file(tmp_path, bytes(14), children=record(88, bytes(14), 2))
        )


def test_section_selection_skips_unselected_corrupt_payload(tmp_path):
    path = make_hwp(
        tmp_path / "sections.hwp", body={0: b"invalid", 1: paragraph("selected\r")}
    )
    parser = HwpParser()
    sections = list(parser.iter_sections(path, section_indices=frozenset({1})))
    assert len(sections) == 1
    assert sections[0].index == 1
    assert sections[0].blocks[0].text == "selected"
    with pytest.raises(CorruptedFileError):
        parser.parse(path)


def test_section_iterator_is_lazy(tmp_path):
    path = make_hwp(
        tmp_path / "sections.hwp", body={0: paragraph("first\r"), 1: b"invalid"}
    )
    sections = HwpParser().iter_sections(path)
    assert next(sections).blocks[0].text == "first"
    sections.close()


def test_image_sequence_across_streamed_sections(tmp_path):
    from openhanji.document import ImageRef
    from tests.helpers.hwp_fixtures import picture

    body = paragraph(anchor("gso ") + b"\r\0") + picture()
    path = make_hwp(tmp_path / "images.hwp", body={0: body, 1: body})
    sections = list(HwpParser().iter_sections(path))
    images = [
        block
        for section in sections
        for block in section.blocks
        if isinstance(block, ImageRef)
    ]
    assert [image.image_seq for image in images] == [0, 1]
