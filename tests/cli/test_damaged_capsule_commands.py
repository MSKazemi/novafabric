"""lineage, comment and provenance commands refuse a damaged capsule and write nothing."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()

#: command -> (arguments, exit code)
COMMANDS: dict[str, tuple[list[str], int]] = {
    "emit-openlineage": (["lineage", "emit-openlineage", "{c}", "-o", "{out}"], 1),
    "lineage import": (["lineage", "import", "{c}"], 1),
    "comment add": (["comment", "add", "--subject", "{c}", "--body", "note"], 2),
    "provenance bind": (["provenance", "bind", "--capsule", "{c}", "--write"], 2),
}


def _capsule(path: Path, manifest: str | None) -> Path:
    path.mkdir(parents=True)
    if manifest is not None:
        (path / "capsule.yaml").write_text(manifest, encoding="utf-8")
    (path / "lineage.jsonl").write_text("", encoding="utf-8")
    return path


def _tree(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def _run(name: str, target: Path, tmp_path: Path) -> tuple[int, str]:
    out = tmp_path / "events.ndjson"
    argv = [a.format(c=target, out=out) for a in COMMANDS[name][0]]
    result = runner.invoke(app, argv)
    return result.exit_code, " ".join(result.output.split())


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_DB_PATH", str(tmp_path / "lineage.db"))


@pytest.mark.parametrize("manifest", ["run_id: [x", "", "- a\n", None])
@pytest.mark.parametrize("name", list(COMMANDS))
def test_damaged_capsule_is_refused(name: str, manifest: str | None, tmp_path: Path) -> None:
    capsule = _capsule(tmp_path / "capsule", manifest)
    before = _tree(capsule)

    code, output = _run(name, capsule, tmp_path)

    assert code == COMMANDS[name][1], output
    assert "error:" in output
    assert _tree(capsule) == before
    assert not (tmp_path / "events.ndjson").exists()


@pytest.mark.parametrize("name", list(COMMANDS))
def test_readable_capsule_is_accepted(name: str, tmp_path: Path) -> None:
    capsule = _capsule(tmp_path / "capsule", "run_id: run_1\n")

    code, output = _run(name, capsule, tmp_path)

    assert code == 0, output


def test_emit_sends_nothing_when_one_capsule_of_a_batch_is_damaged(tmp_path: Path) -> None:
    _capsule(tmp_path / "runs" / "a", "run_id: a\n")
    _capsule(tmp_path / "runs" / "b", "run_id: [x")

    code, output = _run("emit-openlineage", tmp_path / "runs", tmp_path)

    assert code == 1, output
    assert not (tmp_path / "events.ndjson").exists()


def test_import_indexes_the_rest_of_a_batch_and_fails(tmp_path: Path) -> None:
    _capsule(tmp_path / "runs" / "a", "run_id: [x")
    _capsule(tmp_path / "runs" / "b", "run_id: b\n")

    code, output = _run("lineage import", tmp_path / "runs", tmp_path)

    assert code == 1, output
    assert "indexed b" in output


@pytest.mark.parametrize("name", ["emit-openlineage", "lineage import"])
def test_empty_runs_directory_still_exits_0(name: str, tmp_path: Path) -> None:
    (tmp_path / "runs").mkdir()

    code, output = _run(name, tmp_path / "runs", tmp_path)

    assert code == 0, output


def test_bind_with_nothing_to_bind_still_exits_0(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path / "capsule", "run_id: run_1\n")

    result = runner.invoke(app, ["provenance", "bind", "--capsule", str(capsule), "--json"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == {"media_provenance": None, "bound": 0}
