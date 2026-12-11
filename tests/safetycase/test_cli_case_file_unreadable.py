"""``nova safety-case verify|export`` on a case file it cannot read: exit 1, never a traceback.

``_load_case`` checked only that the path existed and caught only
``JSONDecodeError``: a directory or unreadable file ended in an ``OSError``
traceback, a non-UTF-8 file in a ``UnicodeDecodeError`` traceback, and a FIFO
blocked the read forever.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from novafabric.cli.safety_case import safety_case_app

runner = CliRunner()

RUN = "01HXAY7M5JZ8R7K4P9DPBYK2WX"


def _capsule(tmp_path: Path) -> Path:
    cap = tmp_path / RUN
    cap.mkdir()
    (cap / "capsule.yaml").write_text(f"run_id: {RUN}\n")
    (cap / "completeness.json").write_text(json.dumps({"run_id": RUN}))
    return cap


def _export(case_file: Path) -> Result:
    return runner.invoke(safety_case_app, ["export", str(case_file), "--format", "json"])


def _assert_refused(result: Result, says: str) -> None:
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert says in result.output


# -- success ------------------------------------------------------------------------


def test_a_built_case_still_exports_and_verifies(tmp_path: Path) -> None:
    cap = _capsule(tmp_path)
    case_file = tmp_path / "case.json"
    built = runner.invoke(safety_case_app, ["build", str(cap), "-o", str(case_file)])
    assert built.exit_code == 0, built.output

    exported = _export(case_file)
    assert exported.exit_code == 0, exported.output
    assert json.loads(exported.stdout)["template_id"] == "clymer-generic-v0"

    verified = runner.invoke(
        safety_case_app, ["verify", str(case_file), "--capsule", str(cap)]
    )
    assert verified.exit_code == 0, verified.output


# -- failure ------------------------------------------------------------------------


def test_a_directory_is_refused_not_a_traceback(tmp_path: Path) -> None:
    case_dir = tmp_path / "case.json"
    case_dir.mkdir()
    _assert_refused(_export(case_dir), "not a regular file")


def test_a_directory_is_refused_by_verify_too(tmp_path: Path) -> None:
    cap = _capsule(tmp_path)
    case_dir = tmp_path / "case.json"
    case_dir.mkdir()
    result = runner.invoke(safety_case_app, ["verify", str(case_dir), "--capsule", str(cap)])
    _assert_refused(result, "not a regular file")


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs os.mkfifo")
def test_a_fifo_is_refused_without_blocking(tmp_path: Path) -> None:
    fifo = tmp_path / "case.json"
    os.mkfifo(fifo)
    _assert_refused(_export(fifo), "not a regular file")


def test_a_non_utf8_file_is_a_named_error(tmp_path: Path) -> None:
    case_file = tmp_path / "case.json"
    case_file.write_bytes(b'{"x": "\xff\xfe"}')
    _assert_refused(_export(case_file), "not UTF-8")


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root reads mode-000 files"
)
def test_an_unreadable_file_is_a_named_error(tmp_path: Path) -> None:
    case_file = tmp_path / "case.json"
    case_file.write_text("{}", encoding="utf-8")
    case_file.chmod(0)
    try:
        _assert_refused(_export(case_file), "Cannot read safety-case file")
    finally:
        case_file.chmod(0o600)


# -- edge cases -----------------------------------------------------------------------


def test_deeply_nested_json_is_malformed_not_a_recursion_traceback(tmp_path: Path) -> None:
    case_file = tmp_path / "case.json"
    case_file.write_text("[" * 200_000 + "]" * 200_000, encoding="utf-8")
    _assert_refused(_export(case_file), "Malformed safety-case JSON")


def test_a_missing_file_keeps_its_message(tmp_path: Path) -> None:
    _assert_refused(_export(tmp_path / "absent.json"), "Safety-case file not found")


def test_verify_help_documents_exit_1() -> None:
    result = runner.invoke(safety_case_app, ["verify", "--help"], env={"COLUMNS": "300"})
    assert result.exit_code == 0
    assert "1 the capsule or case file is missing" in result.output
