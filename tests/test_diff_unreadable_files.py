"""A capsule entry that cannot be read means "cannot compare" (ADR-0303 Amendment 2)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.diff import CapsuleFileError, DiffEngine
from novafabric.diff import _engine as engine

needs_unprivileged = pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="file permissions are not enforced for this user",
)


def _capsule(root: Path, name: str) -> Path:
    capsule = root / name
    (capsule / "outputs" / "nested").mkdir(parents=True)
    (capsule / "capsule.yaml").write_text("run_id: r\n", encoding="utf-8")
    (capsule / "model-calls.jsonl").write_text("{}\n", encoding="utf-8")
    (capsule / "tool-calls.jsonl").write_text("{}\n", encoding="utf-8")
    (capsule / "outputs" / "nested" / "result.txt").write_text("same", encoding="utf-8")
    return capsule


@pytest.fixture
def restore_modes() -> Iterator[list[Path]]:
    changed: list[Path] = []
    yield changed
    for path in changed:
        path.chmod(0o700)


@needs_unprivileged
@pytest.mark.parametrize(
    ("rel", "mode"),
    [
        ("model-calls.jsonl", 0o000),
        ("tool-calls.jsonl", 0o000),
        ("outputs/nested/result.txt", 0o000),
        ("outputs/nested", 0o000),  # cannot be listed
        ("outputs/nested", 0o600),  # listed, entries cannot be examined
        ("outputs", 0o000),
        ("capsule.yaml", 0o000),
    ],
)
def test_unreadable_entry_is_cannot_compare(
    tmp_path: Path, restore_modes: list[Path], rel: str, mode: int
) -> None:
    a, b = _capsule(tmp_path, "a"), _capsule(tmp_path, "b")
    (b / rel).chmod(mode)
    restore_modes.append(b / rel)

    with pytest.raises(CapsuleFileError):
        DiffEngine().compare(a, b)

    result = CliRunner().invoke(app, ["diff", str(a), str(b)])
    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit)


def test_output_files_are_opened_from_the_capsule_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The listing is not trusted for the parent directories at open time."""
    a, b = _capsule(tmp_path, "a"), _capsule(tmp_path, "b")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "result.txt").write_text("other", encoding="utf-8")
    walk = engine._output_files

    def walk_then_replace(capsule: Path) -> dict[str, Path]:
        found = walk(capsule)
        if capsule == b:
            (b / "outputs" / "nested").rename(tmp_path / "moved")
            (b / "outputs" / "nested").symlink_to(elsewhere, target_is_directory=True)
        return found

    monkeypatch.setattr(engine, "_output_files", walk_then_replace)

    with pytest.raises(CapsuleFileError):
        DiffEngine().compare(a, b)


def test_output_removed_after_the_walk_reads_as_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    a, b = _capsule(tmp_path, "a"), _capsule(tmp_path, "b")
    walk = engine._output_files

    def walk_then_remove(capsule: Path) -> dict[str, Path]:
        found = walk(capsule)
        if capsule == b:
            (b / "outputs" / "nested" / "result.txt").unlink()
        return found

    monkeypatch.setattr(engine, "_output_files", walk_then_remove)

    report = DiffEngine().compare(a, b)
    assert [c["path"] for c in report.output_changes] == ["outputs/nested/result.txt"]
