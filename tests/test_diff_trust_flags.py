"""``nova diff`` and ``GET /api/diff`` say when a side cannot be taken at its word.

A comparison is still answered, with the same exit code, but it names a capsule whose
seal check fails or whose capture recorded that it stopped or was tampered with.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from _flagged_capsule import INCOMPLETE, TAMPERED, flagged_capsule
from _sealed_capsule import seal_home, sealed_capsule
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.serve.app import create_app

TOKEN = "t" * 32
SEAL_FAILED = "the capsule's seal failed verification"


@pytest.fixture
def pair(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """Two sealed capsules; ``run-b`` was changed after sealing."""
    seal_home(tmp_path / "home", monkeypatch)
    run_a = sealed_capsule(tmp_path / "run-a")
    run_b = sealed_capsule(tmp_path / "run-b")
    with (run_b / "model-calls.jsonl").open("a") as stream:
        stream.write(json.dumps({"model_call_id": "added-after-sealing"}) + "\n")
    return run_a, run_b


def _api(tmp_path: Path) -> dict[str, object]:
    client = TestClient(
        create_app(capsule_dir=tmp_path, token=TOKEN), base_url="http://127.0.0.1"
    )
    response = client.get(
        "/api/diff",
        params={"run_a": "run-a", "run_b": "run-b"},
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    assert response.status_code == 200, response.text
    return response.json()  # type: ignore[no-any-return]


@pytest.mark.parametrize("output_format", ["text", "json", "github-annotation"])
def test_cli_diff_warns_about_a_seal_that_fails(
    pair: tuple[Path, Path], output_format: str
) -> None:
    run_a, run_b = pair

    result = CliRunner().invoke(
        app, ["diff", str(run_a), str(run_b), "--output-format", output_format]
    )

    assert result.exit_code == 0
    warnings = [line for line in result.stderr.splitlines() if SEAL_FAILED in line]
    assert len(warnings) == 1
    assert "run-b" in warnings[0]
    if output_format == "json":
        trust = json.loads(result.stdout)["trust"]
        assert trust["a"]["seal_check"] == "verified"
        assert trust["b"]["seal_check"] == "invalid"
        assert trust["b"]["seal_reason"]
    if output_format == "github-annotation":
        assert any(
            line.startswith("::warning") and SEAL_FAILED in line
            for line in result.stdout.splitlines()
        )


def test_api_diff_says_which_side_fails_its_seal(
    pair: tuple[Path, Path], tmp_path: Path
) -> None:
    document = _api(tmp_path)

    assert document["trust"]["a"]["seal_check"] == "verified"  # type: ignore[index]
    assert document["trust"]["b"]["seal_check"] == "invalid"  # type: ignore[index]
    [warning] = document["trust_warnings"]  # type: ignore[misc]
    assert warning.startswith(f"run-b: {SEAL_FAILED}")


def test_diff_carries_the_capture_flags(tmp_path: Path) -> None:
    run_a = flagged_capsule(tmp_path / "run-a", INCOMPLETE, sealed=False)
    run_b = flagged_capsule(tmp_path / "run-b", TAMPERED, sealed=False)

    result = CliRunner().invoke(app, ["diff", str(run_a), str(run_b), "--json"])
    document = _api(tmp_path)

    assert result.exit_code == 0
    for answer in (json.loads(result.stdout), document):
        assert answer["trust"]["a"]["capture_incomplete"] is True
        assert answer["trust"]["b"]["capture_tampered"] == TAMPERED["capture_tampered"]
    assert "capture_tampered" in result.stderr
    # The incomplete-capsule warning already names run-a; it is not said twice.
    assert "capture_incomplete:" not in result.stderr
    assert len(document["trust_warnings"]) == 2  # type: ignore[arg-type]


def test_two_capsules_with_nothing_to_report_raise_no_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seal_home(tmp_path / "home", monkeypatch)
    run_a = sealed_capsule(tmp_path / "run-a")
    run_b = sealed_capsule(tmp_path / "run-b")

    result = CliRunner().invoke(app, ["diff", str(run_a), str(run_b), "--json"])
    document = _api(tmp_path)

    assert result.stderr == ""
    for answer in (json.loads(result.stdout), document):
        assert not {"trust", "trust_warnings"} & set(answer)
