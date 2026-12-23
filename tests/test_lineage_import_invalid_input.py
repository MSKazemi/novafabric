"""``nova lineage import`` fails when a capsule's ``lineage.jsonl`` cannot be imported."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.lineage import lineage_app

runner = CliRunner()


@pytest.fixture(autouse=True)
def _db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_DB_PATH", str(tmp_path / "lineage.db"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))


def _capsule(root: Path, name: str, lineage: str | None) -> Path:
    cap = root / name
    cap.mkdir(parents=True)
    (cap / "capsule.yaml").write_text(f"run_id: {name}\n")
    if lineage is not None:
        (cap / "lineage.jsonl").write_text(lineage)
    return cap


@pytest.mark.parametrize("bad", ["not-json\n", '{"edge_type": "consumed"}\n'])
def test_invalid_lineage_exits_1(tmp_path: Path, bad: str) -> None:
    result = runner.invoke(lineage_app, ["import", str(_capsule(tmp_path, "r1", bad))])

    assert result.exit_code == 1, result.output
    assert "skipped r1" in result.output


def test_one_invalid_capsule_fails_the_directory_and_the_rest_are_indexed(
    tmp_path: Path,
) -> None:
    _capsule(tmp_path / "runs", "a-bad", "not-json\n")
    _capsule(tmp_path / "runs", "b-good", "")

    result = runner.invoke(lineage_app, ["import", str(tmp_path / "runs")])

    assert result.exit_code == 1, result.output
    assert "indexed b-good" in result.output


def test_a_capsule_without_lineage_is_not_a_failure(tmp_path: Path) -> None:
    result = runner.invoke(lineage_app, ["import", str(_capsule(tmp_path, "r1", None))])

    assert result.exit_code == 0, result.output
    assert "no lineage.jsonl" in result.output
