import importlib
import pickle
import subprocess
import sys

import pytest

import openhanji


def test_canonical_package_owns_model_and_exceptions():
    assert (
        openhanji.Paragraph is importlib.import_module("openhanji.document").Paragraph
    )
    assert openhanji.OpenHanjiError.__name__ == "OpenHanjiError"
    for name in ("NotSupportedError", "CorruptedFileError", "UnknownRecordError"):
        assert issubclass(getattr(openhanji, name), openhanji.OpenHanjiError)


def test_canonical_objects_round_trip_with_pickle():
    paragraph = openhanji.Paragraph(text="stored text")
    restored = pickle.loads(pickle.dumps(paragraph))
    assert type(restored) is openhanji.Paragraph
    assert restored.text == "stored text"


def test_module_command_reports_the_current_version():
    result = subprocess.run(
        [sys.executable, "-m", "openhanji", "--version"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert openhanji.__version__ in result.stdout


def test_published_converter_imports_delegate_to_current_implementations():
    from openhanji.converters import JsonMode, to_json, to_markdown, to_text
    from openhanji.converters.markdown import to_markdown as markdown
    from openhanji.converters.text import to_text as text
    from openhanji.document import JsonMode as mode

    assert to_markdown is markdown
    assert to_text is text
    assert JsonMode is mode
    doc = openhanji.Document()
    for projection in ("flat", "structured"):
        with pytest.warns(DeprecationWarning):
            actual = to_json(doc, mode=projection)
        with pytest.warns(DeprecationWarning):
            expected = doc.to_json(mode=projection)
        assert actual == expected
    with pytest.raises(ValueError):
        to_json(doc, mode="unknown")


def test_published_model_paths_resolve_to_canonical_classes():
    from openhanji.models.document import Paragraph

    assert Paragraph is openhanji.Paragraph
    encoded = pickle.dumps(Paragraph(text="retained"), protocol=0)
    published_path = encoded.replace(
        b"copenhanji.document\n", b"copenhanji.models.document\n"
    )
    assert published_path != encoded
    restored = pickle.loads(published_path)
    assert type(restored) is Paragraph
    assert restored.text == "retained"


@pytest.mark.parametrize(
    "module_name,old_name,new_name",
    [
        ("openhanji", "HancomDocument", "DocumentProtocol"),
        ("openhanji.parsers", "HancomDocument", "DocumentProtocol"),
        ("openhanji.parsers.base", "HancomDocument", "DocumentProtocol"),
        ("openhanji.parsers.base", "HancomMetadata", "MetadataProtocol"),
    ],
)
def test_deprecated_protocol_imports_preserve_identity_and_name_replacement(
    module_name, old_name, new_name
):
    module = importlib.import_module(module_name)
    with pytest.warns(
        DeprecationWarning,
        match=rf"{old_name} is deprecated in OpenHanji 0\.1\.1\. Use {new_name}\.",
    ):
        alias = getattr(module, old_name)
    assert alias is getattr(openhanji, new_name)
    encoded = pickle.dumps(alias, protocol=0)
    old_path = encoded.replace(new_name.encode(), old_name.encode())
    with pytest.warns(DeprecationWarning):
        assert pickle.loads(old_path) is alias


def test_document_and_metadata_satisfy_neutral_protocols():
    assert isinstance(openhanji.Document(), openhanji.DocumentProtocol)
    assert isinstance(openhanji.Metadata(), openhanji.MetadataProtocol)
