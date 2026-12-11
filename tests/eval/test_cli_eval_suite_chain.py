"""``nova eval suite-chain verify`` (ADR-0154 D4 / NF-230, experimental): exit codes and output.

0 intact, 1 broken, 2 input error, 3 incomplete; the honesty line on every report.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from novafabric.cli.main import app
from novafabric.eval.integrity.suite_chain import HONESTY_LINE

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "eval-suite-chain"
VALID = FIXTURES / "valid"
INVALID = FIXTURES / "invalid"

runner = CliRunner()


def _verify(*args: str) -> Result:
    return runner.invoke(app, ["eval", "suite-chain", "verify", *args])


def _flat(text: str) -> str:
    return " ".join(text.split())


def test_intact_exits_0() -> None:
    result = _verify(
        str(VALID / "provenance.json"), "--root", str(VALID / "root"),
        "--capsule", str(VALID / "capsule"),
    )
    assert result.exit_code == 0, result.output
    assert "Suite fixture-suite 1.0.0: intact" in result.output
    assert "digests re-hashed=4 scores walked=3" in result.output
    assert _flat(HONESTY_LINE) in _flat(result.output)


def test_incomplete_exits_3() -> None:
    result = _verify(str(VALID / "provenance.json"))
    assert result.exit_code == 3, result.output
    assert ": incomplete" in result.output
    assert "unchecked: no artifact root" in result.output
    assert "unchecked: no capsule" in result.output
    assert _flat(HONESTY_LINE) in _flat(result.output)


def test_broken_exits_1_and_names_each_break() -> None:
    result = _verify(
        str(INVALID / "provenance.json"), "--root", str(VALID / "root"),
        "--capsule", str(INVALID / "capsule"),
    )
    assert result.exit_code == 1, result.output
    for kind in ("altered_scorer", "missing_scorer", "calibration_mismatch",
                 "unbound_score", "score_kind_mismatch"):
        assert f"BROKEN {kind}:" in result.output
    assert _flat(HONESTY_LINE) in _flat(result.output)


@pytest.mark.parametrize(
    ("doc", "extra", "code", "verdict"),
    [
        (VALID, ("--root", str(VALID / "root"), "--capsule", str(VALID / "capsule")), 0, "intact"),
        (VALID, (), 3, "incomplete"),
        (INVALID, ("--root", str(VALID / "root")), 1, "broken"),
    ],
)
def test_json_carries_the_verdict_and_the_same_exit_code(
    doc: Path, extra: tuple[str, ...], code: int, verdict: str
) -> None:
    result = _verify(str(doc / "provenance.json"), *extra, "--json")
    assert result.exit_code == code, result.output
    report = json.loads(result.stdout)
    assert report["verdict"] == verdict
    assert report["honesty_line"] == HONESTY_LINE
    assert report["provenance_digest"].startswith("sha256:")


def _assert_input_error(result: Result, needle: str) -> None:
    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit)  # a clean exit, not a traceback
    assert needle in result.output


def test_a_missing_document_is_an_input_error(tmp_path: Path) -> None:
    _assert_input_error(_verify(str(tmp_path / "absent.json")), "cannot open")


def test_an_invalid_document_is_an_input_error(tmp_path: Path) -> None:
    bad = tmp_path / "suite.json"
    bad.write_text("{not json", encoding="utf-8")
    _assert_input_error(_verify(str(bad)), "not JSON")


def test_a_deeply_nested_document_exits_2_not_1(tmp_path: Path) -> None:
    """A RecursionError traceback exited 1, the code that means "broken"."""
    bad = tmp_path / "suite.json"
    bad.write_text("[" * 100_000 + "]" * 100_000, encoding="utf-8")
    result = _verify(str(bad))
    assert isinstance(result.exception, SystemExit), result.exception
    _assert_input_error(result, "nested too deeply")


def test_a_root_that_is_not_a_directory_is_an_input_error(tmp_path: Path) -> None:
    _assert_input_error(
        _verify(str(VALID / "provenance.json"), "--root", str(tmp_path / "nope")),
        "artifact root is not a directory",
    )


def test_a_missing_capsule_is_an_input_error(tmp_path: Path) -> None:
    _assert_input_error(
        _verify(str(VALID / "provenance.json"), "--capsule", str(tmp_path / "nope")),
        "capsule directory not found",
    )


def test_an_unreadable_scores_file_is_an_input_error(tmp_path: Path) -> None:
    (tmp_path / "scores.jsonl").write_text('{"not": "a score"}\n', encoding="utf-8")
    _assert_input_error(
        _verify(str(VALID / "provenance.json"), "--capsule", str(tmp_path)),
        "could not read scores.jsonl",
    )


def test_an_empty_capsule_is_incomplete(tmp_path: Path) -> None:
    result = _verify(
        str(VALID / "provenance.json"), "--root", str(VALID / "root"), "--capsule", str(tmp_path)
    )
    assert result.exit_code == 3, result.output
    assert "the capsule has no scores" in result.output


def test_the_group_lists_verify() -> None:
    result = runner.invoke(app, ["eval", "suite-chain", "--help"])
    assert result.exit_code == 0
    assert "verify" in result.output
