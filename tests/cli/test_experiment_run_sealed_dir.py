"""``nova experiment run`` refuses a sealed-capsule experiments directory before it runs anything.

The store check used to sit in ``save_experiment``, after every dataset item had
run: a command with side effects ran N times, then the result was refused. The
refusal now comes first, exit 2, and the target command is never started.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from _sealed_capsule import nothing_added, seal_home, sealed_capsule
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()


def _dataset(tmp_path: Path) -> Path:
    path = tmp_path / "items.jsonl"
    rows = [
        json.dumps({"item_id": f"i{k}", "input": f"a{k}", "expected": f"a{k}"}) for k in range(3)
    ]
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    return path


def _marker_code(marker: Path) -> str:
    """A target command that leaves a line in *marker* every time it is started."""
    return f"open({str(marker)!r}, 'a').write('started\\n'); print('x')"


def _setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    seal_home(tmp_path / "home", monkeypatch)
    capsule = sealed_capsule(tmp_path / "capsule")
    return capsule, tmp_path / "started.txt"


def _args(tmp_path: Path, marker: Path, *extra: str) -> list[str]:
    return [
        "experiment",
        "run",
        "--dataset",
        str(_dataset(tmp_path)),
        "--target",
        "stub-agent@1.0.0",
        "--runs-dir",
        str(tmp_path / "runs"),
        *extra,
        sys.executable,
        "-c",
        _marker_code(marker),
    ]


def test_flag_inside_a_sealed_capsule_refuses_before_the_first_item(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule, marker = _setup(tmp_path, monkeypatch)
    done = runner.invoke(app, _args(tmp_path, marker, "--experiments-dir", str(capsule / "exps")))
    assert done.exit_code == 2, done.output
    assert "sealed capsule" in done.output
    assert not marker.exists(), "the target command was started before the refusal"
    assert not (capsule / "exps").exists()
    assert not (tmp_path / "runs").exists(), "a run record was written before the refusal"
    assert nothing_added(capsule)


def test_environment_variable_inside_a_sealed_capsule_refuses_before_the_first_item(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule, marker = _setup(tmp_path, monkeypatch)
    monkeypatch.setenv("NOVAFABRIC_EXPERIMENTS_DIR", str(capsule / "exps"))
    done = runner.invoke(app, _args(tmp_path, marker))
    assert done.exit_code == 2, done.output
    assert not marker.exists()
    assert nothing_added(capsule)


def test_default_store_under_a_sealed_working_directory_refuses_before_the_first_item(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule, marker = _setup(tmp_path, monkeypatch)
    monkeypatch.delenv("NOVAFABRIC_EXPERIMENTS_DIR", raising=False)
    monkeypatch.chdir(capsule)
    done = runner.invoke(app, _args(tmp_path, marker))
    assert done.exit_code == 2, done.output
    assert not marker.exists()
    assert nothing_added(capsule)


def test_the_capsule_itself_as_the_store_refuses_before_the_first_item(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule, marker = _setup(tmp_path, monkeypatch)
    done = runner.invoke(app, _args(tmp_path, marker, "--experiments-dir", str(capsule)))
    assert done.exit_code == 2, done.output
    assert not marker.exists()


def test_an_ordinary_store_still_runs_every_item(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, marker = _setup(tmp_path, monkeypatch)
    done = runner.invoke(app, _args(tmp_path, marker, "--experiments-dir", str(tmp_path / "exps")))
    assert done.exit_code == 0, done.output
    assert marker.read_text().count("started") == 3
    assert len(list((tmp_path / "exps").glob("*.json"))) == 1
