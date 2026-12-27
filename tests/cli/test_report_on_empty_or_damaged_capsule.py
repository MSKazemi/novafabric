"""A command that writes or prints a report refuses an empty or damaged capsule."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()

DAMAGED = "run_id: [unclosed\n  :::\n"

#: command -> (arguments, exit code on refusal)
COMMANDS: dict[str, tuple[list[str], int]] = {
    # A minimal capsule holds no redaction proof, so the crate needs the waiver.
    "export-rocrate": (
        ["export-rocrate", "{cap}", "-o", "{out}", "--allow-unsafe-skips"],
        1,
    ),
    "export-aibom": (["export-aibom", "{cap}"], 1),
    "export-nis2": (["export-nis2", "{cap}", "-o", "{out}", "--incident-id", "i"], 1),
    "export-nist-rmf": (["export-nist-rmf", "{cap}", "-o", "{out}"], 1),
    "export-ropa": (["export-ropa", "{cap}", "-o", "{out}"], 1),
    "aibom generate": (["aibom", "generate", "{cap}"], 1),
    "lineage export-prov": (["lineage", "export-prov", "{cap}"], 1),
    "graph agent": (["graph", "agent", "{cap}", "-o", "{out}"], 1),
    "evidence completeness": (["evidence", "completeness", "{cap}", "-o", "{out}"], 1),
    "evidence bind-custody": (["evidence", "bind-custody", "{cap}", "-o", "{out}"], 1),
    "memory lineage": (["memory", "lineage", "{cap}"], 2),
    "memory trace": (["memory", "trace", "{cap}", "--key", "k"], 2),
    "media list": (["media", "list", "{cap}"], 2),
    "energy report": (["energy", "report", "{cap}"], 2),
    "energy verify": (["energy", "verify", "{cap}"], 2),
    "eval export-inspect": (["eval", "export-inspect", "{cap}", "-o", "{out}"], 2),
    "cost estimate": (["cost", "estimate", "{cap}"], 1),
}


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))


def _run(args: list[str], capsule: Path, out: Path) -> tuple[int, str]:
    result = runner.invoke(app, [a.format(cap=capsule, out=out) for a in args])
    return result.exit_code, result.output


def _assert_nothing_written(capsule: Path, out: Path, before: list[str]) -> None:
    assert not out.exists()
    assert sorted(p.name for p in capsule.iterdir()) == before


@pytest.mark.parametrize("name", sorted(COMMANDS))
@pytest.mark.parametrize("manifest", [None, DAMAGED, ""], ids=["empty-dir", "damaged", "blank"])
def test_refused_and_nothing_written(name: str, manifest: str | None, tmp_path: Path) -> None:
    args, code = COMMANDS[name]
    capsule, out = tmp_path / "cap", tmp_path / "out"
    capsule.mkdir()
    if manifest is not None:
        (capsule / "capsule.yaml").write_text(manifest)
    before = sorted(p.name for p in capsule.iterdir())

    got, output = _run(args, capsule, out)

    assert got == code, output
    _assert_nothing_written(capsule, out, before)


@pytest.mark.parametrize("name", sorted(COMMANDS))
def test_a_minimal_capsule_is_not_refused(name: str, tmp_path: Path) -> None:
    args, _code = COMMANDS[name]
    capsule = tmp_path / "cap"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text("run_id: ok\n")

    got, output = _run(args, capsule, tmp_path / "out")

    assert got == 0, output


def test_aibom_batch_counts_a_blank_capsule_as_failed(tmp_path: Path) -> None:
    capsule = tmp_path / "store" / "cap"
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text("")
    result = runner.invoke(
        app, ["aibom", "generate", "--all", "--capsules-dir", str(tmp_path / "store")]
    )
    assert result.exit_code == 1, result.output
    assert not (capsule / "aibom.json").exists()


def test_pii_status_refuses_a_damaged_manifest_only(tmp_path: Path) -> None:
    capsule = tmp_path / "cap"
    capsule.mkdir()
    args = ["pii", "status", "{cap}"]
    # With no manifest it says "manifest: not found" itself.
    assert _run(args, capsule, tmp_path / "out")[0] == 0
    (capsule / "capsule.yaml").write_text(DAMAGED)
    got, output = _run(args, capsule, tmp_path / "out")
    assert got == 1 and "damaged capsule" in output, output


def test_coverage_report_still_runs_on_a_damaged_capsule(tmp_path: Path) -> None:
    capsule = tmp_path / "cap"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text(DAMAGED)
    got, output = _run(["evidence", "completeness", "{cap}", "--coverage"], capsule, tmp_path)
    assert got == 0, output


@pytest.mark.parametrize(
    ("args", "record"),
    [
        (["cost", "estimate", "{cap}"], "model-calls.jsonl"),
        (["memory", "lineage", "{cap}"], "memory_operations.jsonl"),
        (["energy", "verify", "{cap}"], "energy-receipts.jsonl"),
        (["lineage", "export-prov", "{cap}", "-o", "{out}"], "lineage.jsonl"),
        (["eval", "export-inspect", "{cap}"], "scores.jsonl"),
    ],
    ids=["cost", "memory", "energy", "prov", "inspect"],
)
def test_records_without_a_manifest_are_still_read(
    args: list[str], record: str, tmp_path: Path
) -> None:
    capsule = tmp_path / "cap"
    capsule.mkdir()
    (capsule / record).write_text("")

    got, output = _run(args, capsule, tmp_path / "out")

    assert got == 0, output
