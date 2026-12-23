"""ADR-0322: under ``--hermetic`` the replayed command works on a copy of the working
directory. The caller's directory is never written, and no link leads back into it.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.replay import _workspace
from novafabric.replay._hermetic import LandlockSandbox, build_argv
from novafabric.replay._workspace import WorkspaceError, copy_workspace

from .test_hermetic_replay import LANDLOCK, needs_landlock

runner = CliRunner()


def _tree(root: Path) -> None:
    (root / "data").mkdir(parents=True)
    (root / "data" / "in.txt").write_text("original")
    (root / "gone.txt").write_text("to be removed")


def _snapshot(root: Path) -> dict[str, str]:
    return {
        str(p.relative_to(root)): (f"-> {os.readlink(p)}" if p.is_symlink()
                                   else p.read_text() if p.is_file() else "")
        for p in sorted(root.rglob("*"))
    }


def test_the_copy_never_writes_through_to_the_source(tmp_path: Path) -> None:
    source, dest = tmp_path / "work", tmp_path / "copy"
    _tree(source)
    (tmp_path / "outside.txt").write_text("outside")
    os.link(tmp_path / "outside.txt", source / "hard.txt")
    workspace = copy_workspace(source, dest)

    (dest / "data" / "in.txt").write_text("changed")
    (dest / "hard.txt").write_text("changed")
    (dest / "gone.txt").unlink()
    (dest / "new.txt").write_text("new")

    assert (source / "data" / "in.txt").read_text() == "original"
    assert (tmp_path / "outside.txt").read_text() == "outside"
    assert (source / "gone.txt").exists() and not (source / "new.txt").exists()
    assert workspace.changes() == (3, 1)  # in.txt, hard.txt, new.txt; gone.txt


def test_links_are_copied_as_links_and_special_files_are_left_out(tmp_path: Path) -> None:
    source, dest = tmp_path / "work", tmp_path / "copy"
    _tree(source)
    (tmp_path / "secret").write_text("outside the tree")
    (source / "out").symlink_to(tmp_path / "secret")
    (source / "up").symlink_to(tmp_path)  # a directory link is not descended into
    os.mkfifo(source / "pipe")
    workspace = copy_workspace(source, dest)

    assert os.readlink(dest / "out") == str(tmp_path / "secret")
    assert (dest / "up").is_symlink()
    assert not os.path.lexists(dest / "pipe")
    assert workspace.skipped == 1
    assert workspace.changes() == (0, 0)


def test_the_copy_keeps_modes_and_modification_times(tmp_path: Path) -> None:
    source, dest = tmp_path / "work", tmp_path / "copy"
    _tree(source)
    script = source / "run.sh"
    script.write_text("#!/bin/sh\n")
    script.chmod(0o755)
    os.utime(script, ns=(1_000_000_000, 1_000_000_000))
    copy_workspace(source, dest)
    st = (dest / "run.sh").stat()
    assert (st.st_mode & 0o777, st.st_mtime_ns) == (0o755, 1_000_000_000)


@pytest.mark.parametrize(("limit", "value"), [("MAX_BYTES", 5), ("MAX_ENTRIES", 1)])
def test_a_directory_too_large_to_copy_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: str, value: int
) -> None:
    _tree(tmp_path / "work")
    monkeypatch.setattr(_workspace, limit, value)
    with pytest.raises(WorkspaceError):
        copy_workspace(tmp_path / "work", tmp_path / "copy")


def test_a_copy_inside_its_own_source_is_refused(tmp_path: Path) -> None:
    _tree(tmp_path / "work")
    with pytest.raises(WorkspaceError):
        copy_workspace(tmp_path / "work", tmp_path / "work" / "data" / "copy")


def test_events_name_the_copy_where_they_named_the_directory() -> None:
    events = [{"event": "replay_writes", "paths": ["/w/a", "/w2/b"], "removed": ["/w/c"],
               "renamed": [["/w/d", "/w/e", False]], "capped": False}]
    out = _workspace.relocate_events(events, Path("/w"), Path("/c"))
    assert out[0]["paths"] == ["/c/a", "/w2/b"]
    assert out[0]["removed"] == ["/c/c"]
    assert out[0]["renamed"] == [["/c/d", "/c/e", False]]
    assert events[0]["paths"] == ["/w/a", "/w2/b"]  # the caller's events are untouched


def test_bwrap_binds_the_copy_over_the_working_directory() -> None:
    argv = build_argv(
        "bwrap", ["x"], writable=[Path("/home/u/p"), Path("/tmp/t")], cwd=Path("/home/u/p"),
        runtime_dir=None, sources={Path("/home/u/p"): Path("/tmp/w/tree")},
    )
    binds = [argv[i + 1:i + 3] for i, a in enumerate(argv) if a == "--bind"]
    assert binds == [["/tmp/w/tree", "/home/u/p"], ["/tmp/t", "/tmp/t"]]
    assert argv.count("/tmp/w/tree") == 1


def test_landlock_grants_the_copy_and_not_the_working_directory() -> None:
    argv = LandlockSandbox(python="p", launcher="l", abi=8).wrap(
        ["x"], writable=[Path("/w"), Path("/t")], cwd=Path("/w"),
        sources={Path("/w"): Path("/c")},
    )
    assert argv == ["p", "-I", "-S", "l", "--write", "/c", "--write", "/t",
                    "--chdir", "/c", "--", "x"]


# ── end to end ───────────────────────────────────────────────────────────────

AGENT = """\
import os, pathlib
p = pathlib.Path('data/in.txt')
p.write_text(p.read_text() + '+replayed')
pathlib.Path('gone.txt').unlink(missing_ok=True)
pathlib.Path('new.txt').write_text('new')
try:
    open(os.environ.get('ORIGINAL', '/nonexistent/x'), 'w').write('escaped')
except OSError:
    pass
print('done')
"""


@needs_landlock
def test_a_hermetic_replay_leaves_the_working_directory_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = tmp_path / "work"
    _tree(work)
    (work / "agent.py").write_text(AGENT)
    monkeypatch.chdir(work)
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(tmp_path / "capsules"))
    captured = runner.invoke(app, ["capture", "--", sys.executable, "agent.py"])
    assert captured.exit_code == 0, captured.output
    capsule = next((tmp_path / "capsules").iterdir())
    (work / "data" / "in.txt").write_text("original")
    (work / "gone.txt").write_text("to be removed")
    (work / "new.txt").unlink()
    before = _snapshot(work)

    monkeypatch.setenv("ORIGINAL", str(work / "data" / "in.txt"))  # an absolute path
    replayed = runner.invoke(
        app, ["replay", *LANDLOCK, "--output-dir", str(tmp_path / "replays"), str(capsule)])

    assert replayed.exit_code == 0, replayed.output
    assert _snapshot(work) == before
    result = next((tmp_path / "replays").glob("*/replay_result.yaml")).read_text()
    assert "working_directory_mode: copy-on-write" in result
    assert "files_written_in_overlay: 2" in result  # data/in.txt, new.txt
    assert "files_removed_in_overlay: 1" in result


@needs_landlock
def test_a_hermetic_replay_refuses_a_directory_it_cannot_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = tmp_path / "work"
    _tree(work)
    monkeypatch.chdir(work)
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(tmp_path / "capsules"))
    script = "open('ran', 'w').close()"
    captured = runner.invoke(app, ["capture", "--", sys.executable, "-c", script])
    assert captured.exit_code == 0, captured.output
    capsule = next((tmp_path / "capsules").iterdir())
    (work / "ran").unlink()
    monkeypatch.setattr(_workspace, "MAX_BYTES", 1)

    replayed = runner.invoke(
        app, ["replay", *LANDLOCK, "--output-dir", str(tmp_path / "replays"), str(capsule)])

    assert replayed.exit_code == 5, replayed.output
    assert not (work / "ran").exists()
    result = next((tmp_path / "replays").glob("*/replay_result.yaml")).read_text()
    assert "check: workspace" in result
