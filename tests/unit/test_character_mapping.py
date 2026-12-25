import pytest

import openhanji


def test_explicit_hanyang_mapping_preserves_unmapped_source_characters():
    source = "가\uebd4\ue0bc\ue000\U000f0000"
    assert (
        openhanji.decode_hanyang_pua(source)
        == "가\u110a\u119e\u115f\u1161\u11ae\ue000\U000f0000"
    )
    assert source == "가\uebd4\ue0bc\ue000\U000f0000"


def test_hanyang_mapping_does_not_change_default_document_or_json_text():
    doc = openhanji.Document(body=[openhanji.Paragraph(text="\uebd4")])
    before = doc.to_json(schema_version=2)
    assert doc.to_text() == "\uebd4"
    assert openhanji.decode_hanyang_pua(doc.paragraphs[0].text) == "\u110a\u119e"
    assert doc.to_json(schema_version=2) == before


@pytest.mark.parametrize("text", ["", "ordinary text", "한글\t\nᄊᆞ"])
def test_hanyang_mapping_preserves_text_outside_its_documented_codepoints(text):
    assert openhanji.decode_hanyang_pua(text) == text


def test_undefined_hanyang_entry_retains_its_source_codepoint():
    assert openhanji.decode_hanyang_pua("\uf86a") == "\uf86a"
