"""`nova kg detect|attack-path|blast-radius` take a run id as well as a capsule folder.

The console shows these lines with a run id (``nova kg detect <run> --top 5``), so
the line has to run as copied. The folder form is covered by ``test_kg_detect.py``
and ``test_kg_attack_path.py``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()

_RUN = "01KGRUNID0000000000000000A"

_EDGES = [
    {"edge_type": "uses", "source": {"kind": "run", "ref": "attacker"},
     "target": {"kind": "tool", "ref": "shell"},
     "created_at": "2026-07-02T14:00:00.000Z"},
    {"edge_type": "reads", "source": {"kind": "tool", "ref": "shell"},
     "target": {"kind": "dataset", "ref": "aws_credentials"},
     "created_at": "2026-07-02T14:00:00.000Z"},
]

#: One argv per command, with the capsule reference left open.
_COMMANDS = {
    "detect": ["kg", "detect", "{ref}", "--top", "5"],
    "attack-path": [
        "kg", "attack-path", "{ref}", "--from", "run:attacker",
        "--to", "dataset:aws_credentials", "--max-depth", "6",
    ],
    "blast-radius": ["kg", "blast-radius", "{ref}", "--entity", "run:attacker", "--max-depth", "6"],
}
_EXPECTED = {
    "detect": "SPKG anomaly scan",
    "attack-path": "Attack path found",
    "blast-radius": "aws_credentials",
}


def _argv(command: str, ref: str) -> list[str]:
    return [ref if part == "{ref}" else part for part in _COMMANDS[command]]


def _capsule(path: Path, edges: list[dict[str, Any]] = _EDGES) -> Path:
    path.mkdir(parents=True)
    (path / "capsule.yaml").write_text(f"run_id: {path.name}\n", encoding="utf-8")
    (path / "lineage.jsonl").write_text(
        "".join(json.dumps(e) + "\n" for e in edges), encoding="utf-8"
    )
    return path


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    capsules = tmp_path / "store"
    capsules.mkdir()
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(capsules))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    return capsules


def _need_kuzu(command: str) -> None:
    if command != "detect":
        pytest.importorskip("kuzu")


@pytest.mark.parametrize("command", _COMMANDS)
def test_a_run_id_reads_the_capsule_in_the_store(store: Path, command: str) -> None:
    _need_kuzu(command)
    _capsule(store / _RUN)
    result = runner.invoke(app, _argv(command, _RUN))
    assert result.exit_code == 0, result.output
    assert _EXPECTED[command] in result.output


def test_a_folder_wins_over_a_run_of_the_same_name(store: Path) -> None:
    _capsule(store / _RUN)
    here = Path(_RUN)
    here.mkdir()  # a bare folder, no manifest: these commands have always taken one
    result = runner.invoke(app, _argv("detect", _RUN))
    assert result.exit_code == 0, result.output
    assert "No lineage edges" in result.output


@pytest.mark.parametrize("command", _COMMANDS)
def test_an_unknown_run_id_is_refused_and_says_where_it_looked(store: Path, command: str) -> None:
    result = runner.invoke(app, _argv(command, _RUN))
    assert result.exit_code == 2, result.output
    assert f"No capsule found for '{_RUN}'" in result.stderr
    assert str(store) in result.stderr


@pytest.mark.parametrize("ref", [f"./{_RUN}", f"{_RUN}/", f"../store/{_RUN}x"])
def test_a_path_is_never_looked_up_as_a_run_id(store: Path, ref: str) -> None:
    _capsule(store / _RUN)
    result = runner.invoke(app, _argv("detect", ref))
    assert result.exit_code == 2, result.output
    assert "not a capsule directory" in result.stderr


def test_a_dangling_link_is_not_looked_up_as_a_run_id(store: Path) -> None:
    _capsule(store / _RUN)
    Path(_RUN).symlink_to("gone")
    result = runner.invoke(app, _argv("detect", _RUN))
    assert result.exit_code == 2, result.output
    assert "not a capsule directory" in result.stderr


def test_an_unfinished_run_id_gets_the_resolvers_refusal(store: Path) -> None:
    capsule = _capsule(store / _RUN)
    (capsule / "capsule.yaml").unlink()
    (capsule / "model-calls.jsonl").write_text("{}\n", encoding="utf-8")  # a capture's stream
    result = runner.invoke(app, _argv("detect", _RUN))
    assert result.exit_code == 2, result.output
    assert "never finished" in result.stderr


def test_a_baseline_may_be_a_run_id(store: Path) -> None:
    _capsule(store / _RUN)
    normal = _capsule(store / "01KGRUNID0000000000000000B")
    result = runner.invoke(app, [*_argv("detect", _RUN), "--baseline", normal.name])
    assert result.exit_code == 0, result.output
    assert "2 baseline edges" in " ".join(result.output.split())  # the title wraps


@pytest.mark.parametrize("command", _COMMANDS)
def test_help_says_a_run_id_is_taken(command: str) -> None:
    result = runner.invoke(app, ["kg", command, "--help"], env={"COLUMNS": "200"})
    assert result.exit_code == 0, result.output
    assert "run id" in result.output
