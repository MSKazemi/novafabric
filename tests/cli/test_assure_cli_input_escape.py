"""The assure commands treat document values as text, and refuse a malformed digest list.

Two defects in the ``nova assure-*`` commands:

* ``resolvable_digests`` went straight into ``frozenset(...)``: a dict entry raised
  ``TypeError``, an integer entry raised ``AttributeError`` in the digest comparison (both
  tracebacks), and a string silently became a set of single characters. Anything but a list
  of strings now exits ``2``.
* Ids, statements, paths and error text from the input were printed as Rich markup. A
  value holding ``[/x]`` raised ``MarkupError`` (a traceback); one holding ``[bold]`` was
  restyled. Every such value is now escaped and prints literally.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()

MARKUP = "[/x]"


def _flat(text: str) -> str:
    """Collapse Rich's line wrapping so a value split across lines still matches."""
    return " ".join(text.split())


def _case(case_id: str = "C1", goal: str = "G1", solution: str = "S1") -> dict[str, Any]:
    return {
        "case_id": case_id,
        "nodes": [
            {"id": goal, "type": "goal", "statement": "safe", "supported_by": [solution]},
            {
                "id": solution,
                "type": "solution",
                "statement": "evidence",
                "evidence_refs": [{"ref": "capsule://r", "digest": "a" * 64}],
            },
        ],
    }


def _write(tmp_path: Path, doc: dict[str, Any]) -> Path:
    path = tmp_path / "case.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


# ── resolvable_digests must be a list of strings ──────────────────────────


@pytest.mark.parametrize("command", ["assure-case", "assure-coverage"])
@pytest.mark.parametrize(
    "digests",
    [{"a": 1}, [{"a": 1}], [1, 2], "a" * 64, 7, None],
    ids=["object", "list-of-objects", "list-of-ints", "string", "int", "null"],
)
def test_a_malformed_digest_list_exits_two(
    tmp_path: Path, command: str, digests: object
) -> None:
    doc = _write(tmp_path, {"case": _case(), "resolvable_digests": digests})

    result = runner.invoke(app, [command, str(doc)])

    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert result.exit_code == 2, result.output
    assert "resolvable_digests" in _flat(result.output)


@pytest.mark.parametrize("command", ["assure-case", "assure-coverage"])
def test_a_list_of_digest_strings_is_accepted(tmp_path: Path, command: str) -> None:
    doc = _write(tmp_path, {"case": _case(), "resolvable_digests": ["sha256:" + "a" * 64]})

    result = runner.invoke(app, [command, str(doc), "--json"])

    assert result.exception is None, repr(result.exception)
    assert result.exit_code == 0, result.output


@pytest.mark.parametrize("command", ["assure-case", "assure-coverage"])
def test_an_absent_digest_list_still_means_none_resolve(tmp_path: Path, command: str) -> None:
    doc = _write(tmp_path, {"case": _case()})

    result = runner.invoke(app, [command, str(doc), "--json"])

    assert result.exception is None, repr(result.exception)
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["unsupported_leaves"] == ["S1"]


# ── document values print literally ───────────────────────────────────────


@pytest.mark.parametrize("command", ["assure-case", "assure-coverage"])
def test_markup_in_ids_prints_literally(tmp_path: Path, command: str) -> None:
    doc = _write(
        tmp_path,
        {"case": _case(case_id=f"C{MARKUP}", goal=f"G{MARKUP}", solution=f"S{MARKUP}")},
    )

    result = runner.invoke(app, [command, str(doc)])

    assert result.exception is None, repr(result.exception)
    assert result.exit_code == 0, result.output
    out = _flat(result.output)
    assert f"C{MARKUP}" in out
    assert f"S{MARKUP}" in out  # the unsupported leaf


def test_markup_in_a_defeater_statement_prints_literally(tmp_path: Path) -> None:
    doc = _write(
        tmp_path,
        {
            "case": _case(),
            "resolvable_digests": ["a" * 64],
            "defeaters": [
                {"id": f"D{MARKUP}", "target_node_id": "G1", "statement": f"[bold]no{MARKUP}"}
            ],
        },
    )

    result = runner.invoke(app, ["assure-case", str(doc)])

    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert result.exit_code == 1, result.output  # an open defeater is a failing state
    out = _flat(result.output)
    assert f"D{MARKUP}" in out
    assert f"[bold]no{MARKUP}" in out


def test_markup_in_a_canary_baseline_id_prints_literally(tmp_path: Path) -> None:
    doc = tmp_path / "run.json"
    doc.write_text(
        json.dumps(
            {
                "baseline_id": f"bl{MARKUP}",
                "ran_at": "2026-07-12T00:00:00Z",
                "stack": {"model": "1"},
                "equivalent": False,
            }
        ),
        encoding="utf-8",
    )

    result = runner.invoke(app, ["assure-canary", "record", "--run", str(doc)])

    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert result.exit_code == 1, result.output  # not equivalent: the alarm fires
    assert f"canary for bl{MARKUP} was not equivalent" in _flat(result.output)


def test_markup_in_an_alarm_metric_prints_literally(tmp_path: Path) -> None:
    doc = tmp_path / "window.json"
    doc.write_text(
        json.dumps({"metric": f"m{MARKUP}", "baseline": [1] * 200, "window": [0] * 200}),
        encoding="utf-8",
    )

    result = runner.invoke(app, ["assure-alarm", "check", "--window", str(doc)])

    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert result.exit_code == 1, result.output  # a 200-vs-0 drop is a regression
    assert f"m{MARKUP}" in _flat(result.output)


def test_markup_in_a_missing_path_prints_literally(tmp_path: Path) -> None:
    missing = tmp_path / f"no{MARKUP}.json"

    result = runner.invoke(app, ["assure-impact", "report", "--corpus", str(missing)])

    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert result.exit_code == 2, result.output
    assert f"no{MARKUP}.json" in _flat(result.output).replace(" ", "")
