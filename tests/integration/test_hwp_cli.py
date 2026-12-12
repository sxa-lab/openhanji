import json

import pytest
from click.testing import CliRunner

from openhanji.cli import main
from tests.helpers.hwp_fixtures import make_hwp, paragraph, record


@pytest.mark.parametrize("fmt", ["text", "markdown", "json"])
def test_hwp_extract_and_info(tmp_path, fmt):
    p = make_hwp(tmp_path / "a.hwp")
    result = CliRunner().invoke(main, ["extract", "--stdout", str(p), "-f", fmt])
    assert result.exit_code == 0, result.output
    if fmt == "json":
        assert json.loads(result.stdout)["body"][0]["text"] == "한글 Hello"
    else:
        assert "한글 Hello" in result.stdout
    assert CliRunner().invoke(main, ["info", str(p)]).exit_code == 0


def test_batch_collision_is_preflighted(tmp_path):
    make_hwp(tmp_path / "same.hwp")
    (tmp_path / "same.hwpx").write_bytes(b"invalid")
    out = tmp_path / "out"
    r = CliRunner().invoke(
        main, ["extract", "--preserve-paths", str(tmp_path), "-o", str(out)]
    )
    assert r.exit_code == 1 and "collision" in r.output
    assert not out.exists()


def test_batch_preserves_subdirectories_and_uppercase(tmp_path):
    for folder in ("a", "b"):
        d = tmp_path / folder
        d.mkdir()
        make_hwp(d / "same.HWP")
    out = tmp_path / "out"
    r = CliRunner().invoke(
        main,
        ["extract", "--preserve-paths", str(tmp_path), "-o", str(out), "-f", "text"],
    )
    assert r.exit_code == 0, r.output
    assert (out / "a/same.txt").read_text() == "한글 Hello"
    assert (out / "b/same.txt").read_text() == "한글 Hello"


def test_warnings_do_not_break_json(tmp_path, caplog):
    p = make_hwp(
        tmp_path / "a.hwp", body={0: paragraph("hello\r") + record(999, b"", 1)}
    )
    result = CliRunner().invoke(main, ["extract", "--stdout", str(p), "-f", "json"])
    assert result.exit_code == 0
    assert json.loads(result.stdout)["body"][0]["text"] == "hello"
    assert "tag 999" in caplog.text


@pytest.mark.parametrize("location", ["same", "parent"])
def test_output_directory_may_equal_or_contain_input(tmp_path, location):
    source = tmp_path / "input"
    source.mkdir()
    make_hwp(source / "a.hwp")
    out = source if location == "same" else tmp_path
    result = CliRunner().invoke(
        main, ["extract", "--preserve-paths", str(source), "-o", str(out), "-f", "text"]
    )
    assert result.exit_code == 0, result.output
    assert (out / "a.txt").read_text() == "한글 Hello"


def test_nested_output_is_excluded_from_discovery(tmp_path):
    make_hwp(tmp_path / "a.hwp")
    out = tmp_path / "out"
    out.mkdir()
    make_hwp(out / "stale.hwp")
    result = CliRunner().invoke(
        main,
        ["extract", "--preserve-paths", str(tmp_path), "-o", str(out), "-f", "text"],
    )
    assert result.exit_code == 0, result.output
    assert (out / "a.txt").exists()
    assert not (out / "out/stale.txt").exists()
