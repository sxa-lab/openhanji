import json
import zipfile

import pytest

import openhanji


def document(tmp_path, definition, reference="4"):
    path = tmp_path / "formatting.hwpx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("Contents/header.xml", f"<head>{definition}</head>")
        archive.writestr(
            "Contents/section0.xml",
            f'<sec><p><run charPrIDRef="{reference}"><t>stored</t></run></p></sec>',
        )
    return path


def test_child_formatting_flags_and_hundredth_point_height(tmp_path):
    path = document(
        tmp_path,
        '<charPr id="4" height="1037"><bold/><italic/>'
        '<underline type="BOTTOM"/></charPr>',
    )
    doc = openhanji.open(path, strict=True)
    run = doc.paragraphs[0].runs[0]
    assert run.bold and run.italic and run.underline
    assert run.font_size == 10.37
    assert "***stored***" in doc.to_markdown()
    assert (
        json.loads(doc.to_json(schema_version=2))["nodes"][0]["runs"][0]["font_size"]
        == 10.37
    )


def test_absent_flags_remain_false(tmp_path):
    run = openhanji.open(document(tmp_path, '<charPr id="4"/>')).paragraphs[0].runs[0]
    assert not run.bold and not run.italic and not run.underline


@pytest.mark.parametrize("height", ["invalid", "-1", "2147483648"])
def test_invalid_font_height_is_a_parser_error(tmp_path, height):
    path = document(tmp_path, f'<charPr id="4" height="{height}"/>')
    with pytest.raises(openhanji.CorruptedFileError, match="font height"):
        openhanji.open(path)


def test_duplicate_character_definition_is_not_order_dependent(tmp_path):
    path = document(tmp_path, '<charPr id="4"><bold/></charPr><charPr id="4"/>')
    doc = openhanji.open(path)
    assert doc.paragraphs[0].runs[0].bold is False
    assert doc.report.status == "partial"
    with pytest.raises(openhanji.UnknownRecordError, match="character shape"):
        openhanji.open(path, strict=True)


def test_unresolved_character_reference_is_diagnosed_and_strictly_rejected(tmp_path):
    path = document(tmp_path, '<charPr id="4"/>', reference="9")
    doc = openhanji.open(path)
    assert doc.paragraphs[0].text == "stored"
    assert any(d.feature == "formatting_reference" for d in doc.report.diagnostics)
    with pytest.raises(openhanji.UnknownRecordError, match="character shape"):
        openhanji.open(path, strict=True)


def test_ordinary_formatting_retains_source_definition_and_run_reference(tmp_path):
    path = document(
        tmp_path,
        '<charPr id="4" height="1000" useKerning="1">'
        '<spacing hangul="12"/><strikeout shape="SOLID"/></charPr>',
    )
    doc = openhanji.open(path)
    assert doc.paragraphs[0].runs[0].formatting == {
        "source": "Contents/header.xml",
        "character_shape_id": "4",
    }
    definition = next(
        a
        for a in doc.sections[0].annotations
        if a.get("type") == "formatting_definition"
    )
    assert definition["element_type"] == "charPr"
    assert definition["attributes"]["useKerning"] == "1"
    assert "strikeout" in definition["xml"] and "spacing" in definition["xml"]
    value = json.loads(doc.to_json(schema_version=2))
    assert value["nodes"][0]["runs"][0]["formatting"]["character_shape_id"] == "4"


@pytest.mark.parametrize("reference", ["4", "04"])
def test_numeric_character_ids_resolve_without_changing_source_reference(
    tmp_path, reference
):
    doc = openhanji.open(
        document(tmp_path, '<charPr id="4"><bold/></charPr>', reference)
    )
    assert doc.paragraphs[0].runs[0].bold
    assert doc.paragraphs[0].runs[0].formatting["character_shape_id"] == reference


def test_equivalent_numeric_definition_ids_remain_ambiguous(tmp_path):
    path = document(tmp_path, '<charPr id="4"><bold/></charPr><charPr id="04"/>')
    doc = openhanji.open(path)
    assert not doc.paragraphs[0].runs[0].bold
    assert doc.report.status == "partial"


@pytest.mark.parametrize(
    "attribute,definitions,reason",
    [
        ("paraPrIDRef", "", "Unresolved paragraph shape"),
        ("styleIDRef", "", "Unresolved style"),
        (
            "paraPrIDRef",
            '<paraPr id="9"><align horizontal="LEFT"/></paraPr>'
            '<paraPr id="09"><align horizontal="RIGHT"/></paraPr>',
            "Ambiguous paragraph shape",
        ),
    ],
)
def test_unresolved_paragraph_formatting_preserves_reference(
    tmp_path, attribute, definitions, reason
):
    path = tmp_path / "formatting.hwpx"
    with zipfile.ZipFile(path, "w") as target:
        target.writestr(
            "Contents/header.xml", f'<head><charPr id="4"/>{definitions}</head>'
        )
        target.writestr(
            "Contents/section0.xml",
            f'<sec><p {attribute}="9"><run charPrIDRef="4">'
            "<t>stored</t></run></p></sec>",
        )
    doc = openhanji.open(path)
    assert doc.paragraphs[0].text == "stored"
    assert doc.paragraphs[0].align is None
    key = "paragraph_shape_id" if attribute == "paraPrIDRef" else "style_id"
    assert doc.paragraphs[0].formatting[key] == "9"
    assert any(
        d.feature == "formatting_reference" and reason in d.message
        for d in doc.report.diagnostics
    )
    with pytest.raises(openhanji.UnknownRecordError, match=reason):
        openhanji.open(path, strict=True)


def test_numeric_paragraph_reference_preserves_outline_and_source_id(tmp_path):
    path = document(
        tmp_path,
        '<charPr id="4"/><paraPr id="1"><heading type="OUTLINE" level="1"/></paraPr>',
    )
    with zipfile.ZipFile(path) as source:
        header = source.read("Contents/header.xml")
    with zipfile.ZipFile(path, "w") as target:
        target.writestr("Contents/header.xml", header)
        target.writestr(
            "Contents/section0.xml",
            '<sec><p paraPrIDRef="01"><run charPrIDRef="4">'
            "<t>stored</t></run></p></sec>",
        )
    p = openhanji.open(path).paragraphs[0]
    assert p.style == openhanji.ParagraphStyle.HEADING2
    assert p.formatting["paragraph_shape_id"] == "01"


def test_conflicting_font_ids_never_choose_a_font_by_order(tmp_path):
    header = (
        '<fontface lang="HANGUL"><font id="0" face="First"/>'
        '<font id="00" face="Second"/></fontface>'
        '<charPr id="4"><fontRef hangul="0"/></charPr>'
    )
    doc = openhanji.open(document(tmp_path, header))
    assert doc.paragraphs[0].runs[0].font_face is None
    assert doc.report.status == "partial"
    with pytest.raises(openhanji.UnknownRecordError, match="font"):
        openhanji.open(document(tmp_path, header), strict=True)


def test_declared_empty_font_name_retains_identity_and_latin_fallback(tmp_path):
    header = (
        '<fontface lang="HANGUL"><font id="0" face=""/></fontface>'
        '<fontface lang="LATIN"><font id="0" face="Latin"/></fontface>'
        '<charPr id="4"><fontRef hangul="0" latin="0"/></charPr>'
    )
    doc = openhanji.open(document(tmp_path, header), strict=True)
    assert doc.paragraphs[0].runs[0].font_face == "Latin"
    assert doc.report.status == "complete"


def test_formatting_budget_failure_does_not_leak_definitions_into_reuse(tmp_path):
    from openhanji.parsers.hwpx import HwpxParser

    path = document(tmp_path, '<charPr id="4"><bold/></charPr>')
    parser = HwpxParser()
    parser.max_document_bytes = 150
    with pytest.raises(openhanji.NotSupportedError, match="formatting metadata"):
        parser.parse(path)
    parser.max_document_bytes = 4096
    doc = parser.parse(path)
    definitions = [
        a
        for a in doc.sections[0].annotations
        if a.get("type") == "formatting_definition"
    ]
    assert len(definitions) == 1
    assert doc.paragraphs[0].runs[0].bold
    assert parser._metadata_expansion_bytes == 0


@pytest.mark.parametrize(
    "height,expected", [(500000, 5000.0), (2147483647, 21474836.47)]
)
def test_stored_font_height_has_no_rendering_size_ceiling(tmp_path, height, expected):
    path = document(tmp_path, f'<charPr id="4" height="{height}"/>')
    assert openhanji.open(path).paragraphs[0].runs[0].font_size == expected


def test_zero_padded_font_height_is_decoded_without_large_integer_conversion(tmp_path):
    path = document(tmp_path, '<charPr id="4" height="' + "0" * 5000 + '1037"/>')
    assert openhanji.open(path).paragraphs[0].runs[0].font_size == 10.37


def test_unresolved_reference_reports_its_section_and_clears_active_source(tmp_path):
    from openhanji.parsers.hwpx import HwpxParser

    path = tmp_path / "no-header.hwpx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "Contents/section0.xml",
            '<sec><p><run charPrIDRef="9"><t>stored</t></run></p></sec>',
        )
    parser = HwpxParser()
    doc = parser.parse(path)
    diagnostic = next(
        d for d in doc.report.diagnostics if d.feature == "formatting_reference"
    )
    assert diagnostic.source == "Contents/section0.xml"
    assert diagnostic.source_location["xml_path"] == "/sec/p[0]/run[0]"
    assert doc.paragraphs[0].runs[0].formatting == {"character_shape_id": "9"}
    assert parser._source_part is None
    strict = HwpxParser(strict=True)
    with pytest.raises(openhanji.UnknownRecordError):
        strict.parse(path)
    assert strict._source_part is None


def test_existing_support_type_positional_constructors_remain_compatible():
    from openhanji.parsers.hwpx_support import CharShape, HeaderIndex

    shape = CharShape(True, True, True, 12.5, "#112233", "Hangul", "Latin")
    assert shape.bold and shape.italic and shape.underline
    assert shape.font_size == 12.5 and shape.font_face_latin == "Latin"
    assert shape.reference is None
    faces = {"HANGUL": {"0": "Hangul"}}
    assert HeaderIndex(faces).font_faces is faces


@pytest.mark.parametrize("empty_first", [True, False])
def test_duplicate_style_ids_remain_ambiguous_when_one_name_is_empty(
    tmp_path, empty_first
):
    definitions = ['<style id="7"/>', '<style id="07" name="Named"/>']
    if not empty_first:
        definitions.reverse()
    path = tmp_path / "ambiguous-style.hwpx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "Contents/header.xml", "<head>" + "".join(definitions) + "</head>"
        )
        archive.writestr(
            "Contents/section0.xml",
            '<sec><p styleIDRef="7"><run><t>stored</t></run></p></sec>',
        )
    doc = openhanji.open(path)
    assert doc.paragraphs[0].style_name is None
    assert any(d.feature == "formatting_reference" for d in doc.report.diagnostics)
    with pytest.raises(openhanji.UnknownRecordError, match="style"):
        openhanji.open(path, strict=True)
