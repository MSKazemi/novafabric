"""Rewriting a bundle, and staging one, never goes through a file or folder of others."""

from __future__ import annotations

import os
import zipfile
from collections.abc import Callable
from pathlib import Path

import pytest

from novafabric._safe_path import replacing_file
from novafabric._staging import EXPORT_STAGING
from novafabric.capture import _run_lock
from novafabric.cli import export_evidence
from novafabric.evidence import workspace
from novafabric.evidence.workspace import ExportStagingError, export_workspace


def _mode(path: Path) -> int:
    return path.stat().st_mode & 0o777


def _by_helper(bundle: Path) -> None:
    with replacing_file(bundle) as out, zipfile.ZipFile(out, "w") as zf:
        zf.writestr("a", "new")


def _by_entry_rewrite(bundle: Path) -> None:
    export_evidence._rewrite_zip_entry(bundle, "a", b"new")


@pytest.mark.parametrize("rewrite", [_by_helper, _by_entry_rewrite])
def test_a_rewrite_never_writes_through_a_planted_link(
    tmp_path: Path, rewrite: Callable[[Path], None]
) -> None:
    folder = tmp_path / "out"
    folder.mkdir()
    victim = tmp_path / "victim"
    victim.write_text("keep")
    bundle = folder / "b.zip"
    with zipfile.ZipFile(bundle, "w") as zf:
        zf.writestr("a", "old")
    bundle.chmod(0o640)
    planted = [folder / ".b.zip.reseal.tmp", folder / "b.tmp.zip"]
    for link in planted:
        link.symlink_to(victim)

    rewrite(bundle)

    assert victim.read_text() == "keep"
    assert not bundle.is_symlink() and _mode(bundle) == 0o640
    with zipfile.ZipFile(bundle) as zf:
        assert zf.read("a") == b"new"
    assert sorted(folder.iterdir()) == sorted([bundle, *planted])


def test_a_failed_rewrite_leaves_the_file_and_no_temporary_one(tmp_path: Path) -> None:
    target = tmp_path / "b.zip"
    target.write_bytes(b"old")
    with pytest.raises(RuntimeError), replacing_file(target) as out:
        out.write(b"half")
        raise RuntimeError("stop")
    assert target.read_bytes() == b"old"
    assert list(tmp_path.iterdir()) == [target]


def test_a_staging_folder_open_to_others_is_made_private(tmp_path: Path) -> None:
    area = tmp_path / EXPORT_STAGING
    (area / "KEPT").mkdir(parents=True)
    area.chmod(0o777)
    with export_workspace(tmp_path) as work:
        assert [_mode(area), _mode(work)] == [0o700, 0o700]


def test_a_staging_folder_of_another_user_is_neither_swept_nor_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    area = tmp_path / EXPORT_STAGING
    kept = area / "KEPT"
    kept.mkdir(parents=True)
    area.chmod(0o777)
    os.utime(kept, (0, 0))  # old enough for the sweep
    monkeypatch.setattr(workspace.os, "geteuid", lambda: area.stat().st_uid + 1)
    with pytest.raises(ExportStagingError, match="another user"), export_workspace(tmp_path):
        pytest.fail("the export must not start")
    workspace.sweep_exports(tmp_path)
    assert kept.is_dir() and _mode(area) == 0o777


def test_an_export_that_cannot_lock_its_folder_does_not_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_run_lock, "take", lambda *_a, **_k: None)
    with pytest.raises(ExportStagingError, match="lock"), export_workspace(tmp_path):
        pytest.fail("the export must not start")
    assert list(tmp_path.iterdir()) == []


def test_a_platform_without_locks_still_exports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_run_lock, "fcntl", None)
    with export_workspace(tmp_path) as work:
        assert work.is_dir()
