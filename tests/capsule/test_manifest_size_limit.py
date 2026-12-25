"""Every reader of a capsule manifest stops at one size, and says what was too large."""
from __future__ import annotations

from pathlib import Path

import pytest
import typer
import yaml
from typer.testing import CliRunner

from novafabric._capsule_fs import (
    CapsuleRequiredFileError,
    read_capsule_member_or_none,
    read_required_capsule_member,
    read_required_capsule_text,
)
from novafabric.capsule.orphan import OrphanManager, OrphanManifestError
from novafabric.capsule.writer import ParentCapsuleTracker
from novafabric.capsule_migration._converter import CapsuleMigrator
from novafabric.cli import embodied, frontier_safety, model, provenance, science
from novafabric.cli.migrate_schema import migrate_capsule
from novafabric.cli.seal_propose import seal_app
from novafabric.diff._engine import ComparisonTooLargeError, ReadLimits, _ReadBudget
from novafabric.policy._environment import deployment_environment_from_capsule
from novafabric.serve.capsule_loader import load_capsule_manifest

LIMIT = 16 * 1024 * 1024
OVER = f"larger than {LIMIT} bytes"


def _capsule(tmp_path: Path, size: int = LIMIT + 1) -> Path:
    """A capsule whose manifest is a mapping of *size* bytes, most of them a comment."""
    capsule = tmp_path / "run-1"
    capsule.mkdir(exist_ok=True)
    head = b"run_id: run-1\ndeployment_environment: prod\n# "
    (capsule / "capsule.yaml").write_bytes(head + b"x" * (size - len(head)))
    return capsule


def test_the_shared_readers_refuse_a_manifest_over_the_limit(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    with pytest.raises(yaml.YAMLError, match=OVER):
        load_capsule_manifest(capsule)
    with pytest.raises(CapsuleRequiredFileError, match=OVER):
        read_required_capsule_member(capsule / "capsule.yaml", operation="a test")
    assert read_capsule_member_or_none(capsule / "capsule.yaml") is None


def test_a_manifest_at_the_limit_is_read(tmp_path: Path) -> None:
    assert load_capsule_manifest(_capsule(tmp_path, LIMIT))["run_id"] == "run-1"


def test_other_files_are_not_limited(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, 100)
    (capsule / "outputs").mkdir()
    for name in ("model-calls.jsonl", "outputs/capsule.yaml"):
        (capsule / name).write_bytes(b"x" * (LIMIT + 1))
    assert len(read_required_capsule_member(capsule / "model-calls.jsonl", operation="t") or "")
    text = read_required_capsule_text(capsule, "outputs/capsule.yaml", operation="t")
    assert text and len(text) == LIMIT + 1


@pytest.mark.parametrize("read", [
    lambda c: science._read_manifest(c),
    lambda c: provenance._read_manifest(c),
    lambda c: embodied._load_manifest(str(c)),
    lambda c: model._load_manifest(str(c)),
    lambda c: frontier_safety._load_facet(str(c)),
], ids=["science", "provenance", "embodied", "model", "safety"])
def test_a_command_that_reads_the_manifest_itself_refuses_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], read: object
) -> None:
    capsule = _capsule(tmp_path)
    with pytest.raises(typer.Exit):
        read(capsule)  # type: ignore[operator]
    out = capsys.readouterr()
    said = out.out + out.err
    assert "capsule.yaml" in said and str(LIMIT) in said.replace("\n", "")


def test_the_policy_reader_takes_nothing_from_it(tmp_path: Path) -> None:
    assert deployment_environment_from_capsule(_capsule(tmp_path, 100)) == "prod"
    assert deployment_environment_from_capsule(_capsule(tmp_path)) is None


def test_a_migration_does_not_read_it(tmp_path: Path) -> None:
    with pytest.raises(OSError, match=OVER):
        CapsuleMigrator()._write_migration_edge(tmp_path, _capsule(tmp_path))


def test_a_comparison_refuses_it(tmp_path: Path) -> None:
    with pytest.raises(ComparisonTooLargeError):
        _ReadBudget(ReadLimits()).read_manifest(_capsule(tmp_path), "capsule.yaml")


def _json_manifest(folder: Path, name: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(b'{"run_id": "run-1"}' + b" " * LIMIT)
    return folder / name


def test_the_parent_tracker_and_schema_migration_refuse_a_json_manifest(tmp_path: Path) -> None:
    capsule = _json_manifest(tmp_path / "run-1", "capsule.json").parent
    with pytest.raises(OSError, match=OVER):
        ParentCapsuleTracker(capsule)._read_manifest()

    _json_manifest(capsule, "manifest.json")
    result = migrate_capsule(capsule, dry_run=True, backup=False)
    assert result.failed and OVER in result.result


def test_orphan_recovery_refuses_it(tmp_path: Path) -> None:
    run_id = "01HZ8T0A00YZ2K7N9DPBYK2W01"
    _json_manifest(tmp_path / run_id, "capsule.json")
    with pytest.raises(OrphanManifestError, match=OVER):
        OrphanManager(tmp_path)._read_capsule(run_id)


def test_seal_sign_does_not_sign_it(tmp_path: Path) -> None:
    manifest = _capsule(tmp_path) / "capsule.yaml"
    result = CliRunner().invoke(seal_app, ["sign", str(manifest), "--home", str(tmp_path / "h")])
    assert result.exit_code == 1, result.output
    assert f"{OVER}; nothing was signed." in result.output.replace("\n", " ")
