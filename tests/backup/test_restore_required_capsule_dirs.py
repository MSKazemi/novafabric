"""Restore gives each capsule back its required ``inputs/`` and ``outputs/`` (#233).

A backup set holds regular-file members only, so an empty directory is not in it:
a capsule's empty ``inputs/`` did not come back, and the restored capsule failed
``nova validate`` ("missing directory: inputs") while ``nova restore`` reported
success. Found by the CI backup/restore drill (``scripts/backup_restore_drill.py``),
whose upgrade job restores a set made by the previous release.

The fix is on the restore side only, so it also repairs every set already made:
the manifest schema is unchanged and older binaries still read new sets.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.backup import RestoreError, create_backup, restore_backup
from novafabric.backup.models import MANIFEST_SCHEMA_VERSION, BackupMember
from novafabric.backup.restore import (
    CAPSULE_REQUIRED_DIRS,
    _recreate_required_capsule_dirs,
    _restored_capsule_roots,
)
from novafabric.backup.verify import read_manifest
from novafabric.cli.main import app

runner = CliRunner()


@pytest.fixture()
def _no_signing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("novafabric.backup.create.load_signing_profile", lambda: None)


def _registry(home: Path) -> None:
    from novafabric.registry.store import get_connection, init_schema

    home.mkdir(parents=True, exist_ok=True)
    conn = get_connection(home / "registry.db")
    init_schema(conn)
    conn.close()


def _real_capsule(store: Path) -> Path:
    """A capsule made by the real capture path; its ``inputs/`` is empty."""
    from novafabric.capture.orchestrator import CaptureOrchestrator

    result = CaptureOrchestrator(base_dir=store).run(command=[sys.executable, "-c", "pass"])
    capsule: Path = result.capsule_dir
    assert (capsule / "inputs").is_dir() and not any((capsule / "inputs").iterdir())
    return capsule


def _validate(capsule: Path) -> None:
    result = runner.invoke(app, ["validate", str(capsule)])
    assert result.exit_code == 0, result.output


def _dirs(root: Path) -> set[str]:
    return {
        str(Path(d).relative_to(root) / name)
        for d, names, _files in os.walk(root, followlinks=False)
        for name in names
    }


def _member(path: str, origin: str = "home") -> BackupMember:
    return BackupMember(path=path, sha256="0" * 64, size_bytes=0, kind="blob", origin=origin)  # type: ignore[arg-type]


def test_required_dirs_match_capture_and_validate() -> None:
    """One list: the capture tamper sweep recreates the same set validate requires."""
    from novafabric.capture.tamper import _REQUIRED_DIRS

    assert CAPSULE_REQUIRED_DIRS == _REQUIRED_DIRS == ("inputs", "outputs")


@pytest.mark.usefixtures("_no_signing")
def test_a_capsule_with_an_empty_inputs_dir_restores_valid(tmp_path: Path) -> None:
    home = tmp_path / "home"
    _registry(home)
    capsule = _real_capsule(home / "capsules")
    _validate(capsule)
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path

    rel = capsule.relative_to(home).as_posix()
    manifest = read_manifest(archive)
    # The set carries files only: nothing under the empty inputs/.
    assert not any(m.path.startswith(f"{rel}/inputs/") for m in manifest.members)
    empty = [n for n in CAPSULE_REQUIRED_DIRS if not any((capsule / n).iterdir())]

    target = tmp_path / "restored"
    result = restore_backup(archive, home=target)
    assert result.ok is True, [s for s in result.steps if not s.ok]
    restored = target / rel
    for name in CAPSULE_REQUIRED_DIRS:
        assert (restored / name).is_dir()
    assert list((restored / "inputs").iterdir()) == []
    _validate(restored)
    extract = next(s for s in result.steps if s.name == "extract")
    noun = "directory" if len(empty) == 1 else "directories"
    assert f"{len(empty)} empty capsule {noun} recreated (inputs/, outputs/)" in extract.detail


@pytest.mark.usefixtures("_no_signing")
def test_the_manifest_schema_is_unchanged(tmp_path: Path) -> None:
    """No new manifest field: a set made now is one any released reader accepts."""
    home = tmp_path / "home"
    _registry(home)
    _real_capsule(home / "capsules")
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    manifest = read_manifest(archive)
    assert manifest.manifest_schema_version == MANIFEST_SCHEMA_VERSION == "0.2.1"
    assert "empty_dirs" not in manifest.model_dump()


@pytest.mark.usefixtures("_no_signing")
def test_a_set_whose_capsules_lack_both_dirs_restores_valid(tmp_path: Path) -> None:
    """The shape every set made so far can have: both required dirs empty, so absent."""
    home = tmp_path / "home"
    _registry(home)
    capsule = _real_capsule(home / "runs")
    for name in CAPSULE_REQUIRED_DIRS:
        for child in (capsule / name).iterdir():
            child.unlink()
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    rel = capsule.relative_to(home).as_posix()
    assert not any(
        m.path.startswith((f"{rel}/inputs/", f"{rel}/outputs/"))
        for m in read_manifest(archive).members
    )

    target = tmp_path / "restored"
    result = restore_backup(archive, home=target)
    assert result.ok is True
    for name in CAPSULE_REQUIRED_DIRS:
        assert (target / rel / name).is_dir()
    extract = next(s for s in result.steps if s.name == "extract")
    assert "2 empty capsule directories recreated" in extract.detail


@pytest.mark.usefixtures("_no_signing")
def test_external_capsule_store_gets_its_dirs_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A capsule store named by NOVAFABRIC_CAPSULE_DIR (Docker layout) too."""
    store = tmp_path / "data" / "capsules"
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(store))
    home = tmp_path / "home"
    _registry(home)
    capsule = _real_capsule(store)
    archive = create_backup(tmp_path / "set.tar.gz", home=home, capsule_dir=store).archive_path

    new_store = tmp_path / "new-data" / "capsules"
    target = tmp_path / "restored"
    result = restore_backup(archive, home=target, capsule_dir=new_store)
    assert result.ok is True
    restored = new_store / capsule.relative_to(store)
    assert (restored / "inputs").is_dir()
    _validate(restored)
    # Nothing was created in the home for the external store's capsule.
    assert not (target / capsule.name).exists()


@pytest.mark.usefixtures("_no_signing")
def test_nothing_is_created_outside_restored_capsule_roots(tmp_path: Path) -> None:
    home = tmp_path / "home"
    _registry(home)
    real = home / "capsules" / "run-001"
    (real / "outputs").mkdir(parents=True)
    (real / "capsule.yaml").write_text("run_id: run-001\n")
    (real / "outputs" / "stdout.txt").write_text("hi\n")
    # A capsule a workload wrote into its own outputs/ is data, not a root.
    nested = real / "outputs" / "copy"
    nested.mkdir()
    (nested / "capsule.yaml").write_text("run_id: inner\n")
    # A directory with no capsule.yaml is not a capsule.
    (home / "capsules" / "notes").mkdir()
    (home / "capsules" / "notes" / "readme.txt").write_text("x\n")
    # A capsule.yaml directly in a tree root does not make the tree a capsule.
    (home / "runs").mkdir()
    (home / "runs" / "capsule.yaml").write_text("run_id: stray\n")
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path

    target = tmp_path / "restored"
    assert restore_backup(archive, home=target).ok is True
    assert _dirs(target) == {
        "capsules",
        "capsules/run-001",
        "capsules/run-001/inputs",
        "capsules/run-001/outputs",
        "capsules/run-001/outputs/copy",
        "capsules/notes",
        "runs",
    } | {d for d in _dirs(target) if not d.startswith(("capsules", "runs"))}


def test_existing_entries_are_never_touched(tmp_path: Path) -> None:
    home = tmp_path / "home"
    capsule = home / "capsules" / "run-001"
    (capsule / "outputs").mkdir(parents=True)
    (capsule / "outputs" / "stdout.txt").write_text("kept\n")
    (capsule / "capsule.yaml").write_text("run_id: run-001\n")
    (capsule / "inputs").write_text("a file, not a directory\n")  # validate reports it
    before = (capsule / "outputs").stat().st_mtime_ns

    created = _recreate_required_capsule_dirs(
        home, [_member("capsules/run-001/capsule.yaml")], {"capsule_dir": None}
    )
    assert created == 0
    assert (capsule / "inputs").read_text() == "a file, not a directory\n"
    assert (capsule / "outputs" / "stdout.txt").read_text() == "kept\n"
    assert (capsule / "outputs").stat().st_mtime_ns == before


def test_a_link_in_place_of_a_required_dir_is_left_alone(tmp_path: Path) -> None:
    home = tmp_path / "home"
    capsule = home / "capsules" / "run-001"
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text("run_id: run-001\n")
    outside = tmp_path / "outside"
    (capsule / "inputs").symlink_to(outside)  # dangling: lexists, not exists

    created = _recreate_required_capsule_dirs(
        home, [_member("capsules/run-001/capsule.yaml")], {"capsule_dir": None}
    )
    assert created == 1  # outputs/ only
    assert not outside.exists()
    assert (capsule / "inputs").is_symlink()


def test_a_capsule_root_resolving_outside_its_origin_is_refused(tmp_path: Path) -> None:
    home = tmp_path / "home"
    (home / "capsules").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "capsule.yaml").write_text("run_id: x\n")
    (home / "capsules" / "evil").symlink_to(outside)

    with pytest.raises(RestoreError, match="escapes"):
        _recreate_required_capsule_dirs(
            home, [_member("capsules/evil/capsule.yaml")], {"capsule_dir": None}
        )
    assert sorted(p.name for p in outside.iterdir()) == ["capsule.yaml"]


def test_capsule_roots_are_outermost_markers_below_a_tree() -> None:
    members = [
        _member("capsules/a/capsule.yaml"),
        _member("capsules/a/outputs/inner/capsule.yaml"),
        _member("runs/b/capsule.yaml"),
        _member("runs/capsule.yaml"),
        _member("registry-dir/c/capsule.yaml"),
        _member("external/capsule-dir/d/capsule.yaml", origin="capsule-dir"),
        _member("capsules/e/trace.jsonl"),
    ]
    assert sorted(m.path for m in _restored_capsule_roots(members)) == [
        "capsules/a/capsule.yaml",
        "external/capsule-dir/d/capsule.yaml",
        "runs/b/capsule.yaml",
    ]
