"""Square brackets in user input are text, not rich markup.

``x[/b]`` is a closing tag with nothing open, so printing it unescaped raised
``rich.errors.MarkupError``. For ``nova classify`` that exit status is 1, the
"prohibited tier" verdict.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()

TAG = "x[/b]"
_FLAGS = ["--domain", "general", "--context", "chat"]


def _run(*args: str, exit_code: int) -> str:
    result = runner.invoke(app, list(args), env={"COLUMNS": "400"})
    assert result.exception is None or isinstance(result.exception, SystemExit), repr(
        result.exception
    )
    assert result.exit_code == exit_code, result.output
    return result.output


@pytest.mark.parametrize(
    "args",
    [
        ["--name", TAG, *_FLAGS],
        ["--name", "a", "--domain", TAG, "--context", TAG, "--description", TAG],
    ],
    ids=["name", "domain-context-description"],
)
def test_classify_run_prints_markup_as_text(args: list[str]) -> None:
    assert TAG in _run("classify", "run", *args, exit_code=0)


def test_classify_run_missing_input_path(tmp_path: Path) -> None:
    assert TAG in _run("classify", "run", "--input", str(tmp_path / TAG), exit_code=2)


def test_classify_from_capsule_missing(tmp_path: Path) -> None:
    assert TAG in _run("classify", "from-capsule", str(tmp_path / TAG), exit_code=2)


def test_classify_from_capsule_without_manifest(tmp_path: Path) -> None:
    capsule = tmp_path / TAG
    capsule.mkdir(parents=True)
    assert TAG in _run("classify", "from-capsule", str(capsule), exit_code=2)


def test_classify_from_capsule_name(tmp_path: Path) -> None:
    (tmp_path / "capsule.yaml").write_text(
        f"run_id: r1\nasset:\n  name: '{TAG}'\n  domain: general\n  description: d\n"
    )
    assert TAG in _run("classify", "from-capsule", str(tmp_path), exit_code=0)


def test_classify_matched_item_ids_are_shown() -> None:
    """``[recruitment_screening]`` reads as a style tag to rich and was swallowed."""
    output = _run(
        "classify", "run", "--name", "cv", "--domain", "employment",
        "--context", "recruitment", "--affects-rights",
        exit_code=0,
    )
    table = output.split("Rationale")[0]
    assert "[recruitment_screening]" in table


def test_eval_offline_score_name_from_spec(tmp_path: Path) -> None:
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text("run_id: r1\n")
    # Two equivalent records, so the check has something to compare.
    (capsule / "tool-calls.jsonl").write_text('{"input": "a", "output": "b"}\n' * 2)
    spec = tmp_path / "spec.yaml"
    spec.write_text(f"name: '{TAG}'\ntransform: lower\ninvariant: equal\n")
    output = _run(
        "eval", "offline", "--capsule", str(capsule), "--check", "metamorphic",
        "--spec", str(spec), exit_code=0,
    )
    assert TAG in output


def test_eval_offline_recorded_path(tmp_path: Path) -> None:
    capsule = tmp_path / TAG
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text("run_id: r1\n")
    output = _run(
        "eval", "offline", "--capsule", str(capsule), "--check", "coverage",
        "--declared-tools", "a", "--emit-score", exit_code=0,
    )
    assert TAG in output.replace("\n", "")
