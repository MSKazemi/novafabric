"""A command given a killed run says that it never finished, not that it is not there."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.capture import _run_lock
from novafabric.cli._capsule_ref import (
    CapsuleRefError,
    UnfinishedCapsuleRefError,
    capsule_run_id,
    resolve_capsule_ref,
)
from novafabric.cli.main import app

RUN_ID = "01KZMDB3V38GV86AYTBR77JJQD"
runner = CliRunner()


@pytest.fixture()
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    store = tmp_path / "capsules"
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(store))
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    return store


def _killed(store: Path, *, lock: bool = True, record: str = '{"event": "start"}\n') -> Path:
    capsule = store / RUN_ID
    capsule.mkdir(parents=True)
    (capsule / "trace.jsonl").write_text(record, encoding="utf-8")
    if lock:  # taken and let go without a release, as a killed capture leaves it
        fd = _run_lock.take(store, RUN_ID)
        assert fd is not None
        os.close(fd)
    return capsule


def _said(ref: str) -> str:
    with pytest.raises(UnfinishedCapsuleRefError) as caught:
        resolve_capsule_ref(ref)
    return str(caught.value)


@pytest.mark.parametrize("by", ["path", "id"])
def test_a_killed_run_is_said_to_exist_and_names_the_recovery(store: Path, by: str) -> None:
    capsule = _killed(store)

    said = _said(str(capsule) if by == "path" else RUN_ID)

    assert "never finished" in said
    assert f"the folder {capsule} exists" in said
    assert "with its secrets masked: nova doctor --recover\n" in said
    assert "stays incomplete" in said
    assert "No capsule" not in said


def test_the_named_command_recovers_the_run(store: Path) -> None:
    _killed(store)
    assert "nova doctor --recover" in _said(RUN_ID)

    result = runner.invoke(app, ["doctor", "--recover"])

    assert f"recovered {RUN_ID}" in result.output
    said = _said(RUN_ID)
    assert "recovered already" in said
    assert "--recover" not in said


def test_an_older_run_with_no_lock_needs_legacy(store: Path) -> None:
    _killed(store, lock=False)

    said = _said(RUN_ID)

    assert "once nothing writes to it any more" in said
    assert "nova doctor --recover --legacy" in said


def test_a_run_in_another_store_names_that_store(store: Path, tmp_path: Path) -> None:
    other = tmp_path / "other store"
    capsule = _killed(other)

    assert f"nova doctor --recover --capsules '{other.resolve()}'" in _said(str(capsule))


def test_a_run_that_recorded_nothing_names_no_recovery(store: Path) -> None:
    _killed(store, record="")

    said = _said(RUN_ID)

    assert "recorded nothing" in said
    assert "--recover" not in said


@pytest.fixture()
def held(store: Path) -> Iterator[Path]:
    capsule = _killed(store, lock=False)
    fd = _run_lock.take(store, RUN_ID)
    assert fd is not None
    yield capsule
    _run_lock.release(store, RUN_ID, fd)


def test_a_run_that_is_still_captured_is_not_called_killed(held: Path) -> None:
    said = _said(str(held))

    assert "still running" in said
    assert "never finished" not in said and "--recover" not in said


def test_a_folder_that_is_no_run_is_said_to_exist(store: Path, tmp_path: Path) -> None:
    (tmp_path / "notes").mkdir()

    with pytest.raises(CapsuleRefError, match="No capsule at path") as caught:
        resolve_capsule_ref(str(tmp_path / "notes"))

    assert not isinstance(caught.value, UnfinishedCapsuleRefError)
    assert "The folder exists, but it has no capsule.yaml" in str(caught.value)
    with pytest.raises(CapsuleRefError) as missing:
        resolve_capsule_ref(str(tmp_path / "missing"))
    assert "exists" not in str(missing.value)


def test_the_bundle_store_key_of_a_killed_run(store: Path) -> None:
    capsule = _killed(store)

    assert capsule_run_id(RUN_ID) == RUN_ID
    with pytest.raises(UnfinishedCapsuleRefError):
        capsule_run_id(str(capsule))


@pytest.mark.parametrize(
    ("command", "code"),
    [
        (["replay"], 1),
        (["diff", RUN_ID], 2),
        (["evidence", "completeness"], 1),
        (["diagnose"], 1),
    ],
    ids=lambda value: value[0] if isinstance(value, list) else str(value),
)
def test_commands_say_that_the_run_never_finished(
    store: Path, command: list[str], code: int
) -> None:
    _killed(store)

    result = runner.invoke(app, [*command, RUN_ID], terminal_width=400)

    assert result.exit_code == code, result.output
    said = " ".join(result.output.split())
    assert "never finished" in said
    assert "nova doctor --recover" in said


@pytest.mark.parametrize("command", ["validate", "verify"])
def test_a_run_id_is_reported_on_as_its_path_is(store: Path, command: str) -> None:
    capsule = _killed(store)

    by_id = runner.invoke(app, [command, RUN_ID], terminal_width=400)
    by_path = runner.invoke(app, [command, str(capsule)], terminal_width=400)

    assert (by_id.exit_code, by_path.exit_code) == (1, 1)
    for result in (by_id, by_path):
        said = " ".join(result.output.split())
        assert "incomplete capsule: " in said and "no capsule.yaml" in said
    assert "not found" not in by_id.output.lower()


def test_a_capture_killed_for_real(store: Path) -> None:
    """The state a SIGKILL leaves is the one the message is about."""
    code = "import os, signal; print('x', flush=True); os.kill(os.getppid(), signal.SIGKILL)"
    subprocess.run(
        [sys.executable, "-m", "novafabric.cli.main", "capture", "--", sys.executable, "-c", code],
        capture_output=True, timeout=120, check=False,
    )
    [capsule] = [entry for entry in store.iterdir() if entry.is_dir()]

    said = _said(str(capsule))

    assert "never finished" in said or "still running" in said
