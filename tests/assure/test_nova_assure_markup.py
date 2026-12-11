"""nova assure prints capsule values as plain text, never as Rich markup.

The run id and check messages quote capsule values. Rich reads ``[/x]`` as a closing
tag and raises ``MarkupError`` (a traceback); ``[bold]`` would restyle the report. Every
printed value is escaped, so both print literally.
"""
from __future__ import annotations

import json
from pathlib import Path

import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()

MARKUP = "[/x]"


def _capsule(tmp_path: Path, *, run_id: str, version: str) -> Path:
    cap = tmp_path / "cap"
    cap.mkdir()
    (cap / "capsule.yaml").write_text(
        yaml.dump(
            {
                "schema_version": "1.0.0",
                "run_id": run_id,
                "status": "success",
                "model_call_count": 1,
                "tool_call_count": 0,
                "duration_ms": 1000,
                "novafabric_version": version,
            }
        ),
        encoding="utf-8",
    )
    (cap / "env.lock").write_text(yaml.dump({"python": "3.12.0"}), encoding="utf-8")
    (cap / "model-calls.jsonl").write_text(
        json.dumps({"model_call_id": "m1", "gen_ai.usage.input_tokens": 10}) + "\n",
        encoding="utf-8",
    )
    return cap


def _flat(text: str) -> str:
    return " ".join(text.split())


def test_markup_in_capsule_values_prints_literally(tmp_path: Path) -> None:
    cap = _capsule(tmp_path, run_id=f"r{MARKUP}", version=MARKUP)

    result = runner.invoke(app, ["assure", str(cap)])

    # Exit 0 (no FAIL) returns normally; exit 1 is a SystemExit. Never a MarkupError.
    assert result.exception is None or isinstance(result.exception, SystemExit), repr(
        result.exception
    )
    assert result.exit_code in (0, 1), result.output
    out = _flat(result.output)
    assert f"r{MARKUP}" in out  # the report title
    # LLM03's message quotes the version; a narrow table cell may wrap around it,
    # so count the literal tag instead of matching the whole message.
    assert out.count(MARKUP) >= 2, out


def test_bold_markup_in_the_run_id_is_not_applied(tmp_path: Path) -> None:
    cap = _capsule(tmp_path, run_id="[bold]r1[/bold]", version="0.1.0")

    result = runner.invoke(app, ["assure", str(cap)])

    assert result.exception is None or isinstance(result.exception, SystemExit), repr(
        result.exception
    )
    assert "[bold]r1[/bold]" in _flat(result.output)


def test_a_missing_capsule_path_with_markup_exits_two(tmp_path: Path) -> None:
    result = runner.invoke(app, ["assure", str(tmp_path / f"no{MARKUP}")])

    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert result.exit_code == 2, result.output
    assert f"no{MARKUP}" in _flat(result.output).replace(" ", "")
