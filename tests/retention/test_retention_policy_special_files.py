"""A ``retention-policy.yaml`` that is a FIFO or a device is refused, not waited on.

The registry gates return every ``retention-policy.yaml`` entry, a special file
included, so that reading it fails and the gate refuses
(``retention_policy_unavailable``). ``RetentionPolicy.from_yaml`` read it with
``Path.read_text``, which does not fail on a FIFO: it waits for a writer forever.
``nova capsule delete``, the deletion-mode check of ``nova retention`` and the
finance export hung instead of refusing, and a link to ``/dev/zero`` read until memory ran out. The file is now
opened non-blocking, must be a regular file (a link to one still works), and is
read up to ``MAX_POLICY_BYTES``.

No test reads ``/dev/zero``: a regression would exhaust memory. The FIFO test runs
the read in a daemon thread with a deadline and releases it on teardown, so a
regression fails the test instead of hanging the suite.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.storage._retention import (
    MAX_POLICY_BYTES,
    RetentionPolicy,
    RetentionPolicyFileError,
)

_POLICY = "version: 1\nregistry: prod\nretention_days: 30\ndeletion_mode: defensible\n"
_DEADLINE_S = 10.0

needs_fifo = pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no FIFOs on this platform")


def _release_fifo_reader(fifo: Path) -> None:
    """Unblock a reader stuck in ``open`` (only a regression gets there)."""
    try:
        fd = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
    except OSError:  # no reader waiting: nothing to release
        return
    os.close(fd)


def _load_with_deadline(path: Path) -> tuple[bool, BaseException | None]:
    """``(finished, raised)`` for ``from_yaml(path)`` run under a deadline."""
    outcome: dict[str, BaseException | None] = {"raised": None}

    def run() -> None:
        try:
            RetentionPolicy.from_yaml(path)
        except BaseException as exc:  # noqa: BLE001 - reported to the test
            outcome["raised"] = exc

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(_DEADLINE_S)
    return not worker.is_alive(), outcome["raised"]


# -- the reader -------------------------------------------------------------


@needs_fifo
def test_a_fifo_policy_is_refused_without_waiting(tmp_path: Path) -> None:
    fifo = tmp_path / "retention-policy.yaml"
    os.mkfifo(fifo)
    try:
        finished, raised = _load_with_deadline(fifo)
    finally:
        _release_fifo_reader(fifo)
    assert finished, "from_yaml blocked on a FIFO"
    assert isinstance(raised, RetentionPolicyFileError)
    assert "not a regular file" in str(raised)


def test_a_link_to_a_device_is_refused(tmp_path: Path) -> None:
    devnull = Path(os.devnull)
    if not devnull.exists() or devnull.is_file():
        pytest.skip("no character device at os.devnull")
    link = tmp_path / "retention-policy.yaml"
    link.symlink_to(devnull)
    with pytest.raises(RetentionPolicyFileError, match="not a regular file"):
        RetentionPolicy.from_yaml(link)


def test_a_directory_is_refused(tmp_path: Path) -> None:
    entry = tmp_path / "retention-policy.yaml"
    entry.mkdir()
    with pytest.raises((RetentionPolicyFileError, IsADirectoryError)):
        RetentionPolicy.from_yaml(entry)


def test_an_oversized_policy_is_refused(tmp_path: Path) -> None:
    # Valid YAML: padding comments push it one byte past the cap.
    policy = tmp_path / "retention-policy.yaml"
    body = _POLICY.encode()
    pad = MAX_POLICY_BYTES + 1 - len(body)
    policy.write_bytes(body + b"#" * (pad - 1) + b"\n")
    assert policy.stat().st_size == MAX_POLICY_BYTES + 1
    with pytest.raises(RetentionPolicyFileError, match="larger than"):
        RetentionPolicy.from_yaml(policy)


def test_a_policy_at_the_cap_still_loads(tmp_path: Path) -> None:
    policy = tmp_path / "retention-policy.yaml"
    body = _POLICY.encode()
    policy.write_bytes(body + b"#" * (MAX_POLICY_BYTES - len(body) - 1) + b"\n")
    assert policy.stat().st_size == MAX_POLICY_BYTES
    assert RetentionPolicy.from_yaml(policy).retention_days == 30


def test_a_regular_policy_and_a_link_to_one_both_load(tmp_path: Path) -> None:
    real = tmp_path / "shared-policy.yaml"
    real.write_text(_POLICY, encoding="utf-8")
    link = tmp_path / "retention-policy.yaml"
    link.symlink_to(real)
    assert RetentionPolicy.from_yaml(real).registry == "prod"
    assert RetentionPolicy.from_yaml(link).deletion_mode == "defensible"


def test_missing_and_dangling_entries_are_still_os_errors(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        RetentionPolicy.from_yaml(tmp_path / "absent.yaml")
    dangling = tmp_path / "retention-policy.yaml"
    dangling.symlink_to(tmp_path / "moved-away.yaml")
    with pytest.raises(FileNotFoundError):
        RetentionPolicy.from_yaml(dangling)


def test_non_utf8_bytes_are_a_value_error(tmp_path: Path) -> None:
    policy = tmp_path / "retention-policy.yaml"
    policy.write_bytes(b"registry: \xff\xfe\n")
    with pytest.raises(ValueError):
        RetentionPolicy.from_yaml(policy)


# -- the CLI gate -----------------------------------------------------------


@needs_fifo
def test_capsule_delete_refuses_a_fifo_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.cli.main import app

    home, cwd = tmp_path / "home", tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    run_id = "01M5JDD2Y0VKD0XK5YZ4CZNND8"
    capsule = home / "capsules" / run_id
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(f"run_id: {run_id}\n", encoding="utf-8")
    registry = home / "registries" / "prod"
    registry.mkdir(parents=True)
    fifo = registry / "retention-policy.yaml"
    os.mkfifo(fifo)

    outcome: dict[str, Any] = {}

    def run() -> None:
        outcome["result"] = CliRunner().invoke(
            app,
            ["capsule", "delete", run_id, "--registry", "prod", "--force"],
            env={"COLUMNS": "400"},
        )

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(_DEADLINE_S)
    finished = not worker.is_alive()
    _release_fifo_reader(fifo)

    assert finished, "nova capsule delete blocked on a FIFO policy"
    result = outcome["result"]
    assert isinstance(result.exception, SystemExit), (repr(result.exception), result.output)
    assert result.exit_code == 1, result.output
    assert "retention_policy_unavailable" in result.output
    assert capsule.is_dir()


# -- the sweep loaders (nova retention plan / apply / explain) ----------------


def _call_with_deadline(fn: Any, path: Path) -> tuple[bool, BaseException | None]:
    """``(finished, raised)`` for ``fn(path)`` run under a deadline."""
    outcome: dict[str, BaseException | None] = {"raised": None}

    def run() -> None:
        try:
            fn(path)
        except BaseException as exc:  # noqa: BLE001 - reported to the test
            outcome["raised"] = exc

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(_DEADLINE_S)
    return not worker.is_alive(), outcome["raised"]


@needs_fifo
@pytest.mark.parametrize("loader", ["load_bindings", "load_sweep_options"])
def test_sweep_loaders_refuse_a_fifo_without_waiting(tmp_path: Path, loader: str) -> None:
    from novafabric.retention import sweep

    fifo = tmp_path / "retention-policy.yaml"
    os.mkfifo(fifo)
    try:
        finished, raised = _call_with_deadline(getattr(sweep, loader), fifo)
    finally:
        _release_fifo_reader(fifo)
    assert finished, f"{loader} blocked on a FIFO"
    assert isinstance(raised, RetentionPolicyFileError)


@pytest.mark.parametrize("loader", ["load_bindings", "load_sweep_options"])
def test_sweep_loaders_refuse_an_oversized_policy(tmp_path: Path, loader: str) -> None:
    from novafabric.retention import sweep

    policy = tmp_path / "retention-policy.yaml"
    body = _POLICY.encode()
    policy.write_bytes(body + b"#" * (MAX_POLICY_BYTES - len(body)) + b"\n")
    with pytest.raises(RetentionPolicyFileError, match="larger than"):
        getattr(sweep, loader)(policy)


def test_sweep_loaders_still_read_a_regular_policy_and_a_missing_one(tmp_path: Path) -> None:
    from novafabric.retention.sweep import load_bindings, load_sweep_options

    policy = tmp_path / "retention-policy.yaml"
    policy.write_text(_POLICY, encoding="utf-8")
    assert load_bindings(policy) == []
    assert load_sweep_options(policy).include_capture_capsules is False
    assert load_bindings(tmp_path / "absent.yaml") == []


@needs_fifo
def test_retention_plan_refuses_a_fifo_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.cli.main import app

    home, cwd = tmp_path / "home", tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    (home / "capsules").mkdir(parents=True)
    registry = home / "registries" / "prod"
    registry.mkdir(parents=True)
    fifo = registry / "retention-policy.yaml"
    os.mkfifo(fifo)

    outcome: dict[str, Any] = {}

    def run() -> None:
        outcome["result"] = CliRunner().invoke(
            app, ["retention", "plan", "--registry", "prod"], env={"COLUMNS": "400"}
        )

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(_DEADLINE_S)
    finished = not worker.is_alive()
    _release_fifo_reader(fifo)

    assert finished, "nova retention plan blocked on a FIFO policy"
    result = outcome["result"]
    assert isinstance(result.exception, SystemExit), (repr(result.exception), result.output)
    assert result.exit_code == 1, result.output
    assert "retention_policy_unavailable" in result.output
