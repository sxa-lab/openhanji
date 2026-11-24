import importlib
import pickle
import subprocess
import sys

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
