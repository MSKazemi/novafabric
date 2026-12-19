"""Audit, replay and lineage logs are not written into a sealed capsule.

A writer that runs in the user's workload warns once and skips; the others refuse.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from _seal_capsule import seal_in_place
from typer.testing import CliRunner

from novafabric.audit import AuditEventType, AuditLog
from novafabric.capsule._manifest_write import SealedCapsuleError
from novafabric.cli.main import app

runner = CliRunner()


def _append(log: AuditLog) -> None:
    log.append(AuditEventType.ALERT_DELIVERY, actor="a", resource_id="r")


@pytest.fixture
def capsule(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A sealed capsule that already holds an audit log."""
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    cap = tmp_path / "capsule"
    state = cap / "state"
    state.mkdir(parents=True)
    (cap / "capsule.yaml").write_text("run_id: r1\nstatus: success\n")
    (cap / "trace.jsonl").write_text('{"span":"root"}\n')
    _append(AuditLog(state / "audit.jsonl"))
    seal_in_place(cap, tmp_path / "work")
    return cap


def _stamp(root: Path) -> dict[str, tuple[int, bytes | None]]:
    return {
        p.relative_to(root).as_posix(): (
            p.stat().st_mtime_ns,
            p.read_bytes() if p.is_file() else None,
        )
        for p in sorted([root, *root.rglob("*")])
    }


@pytest.fixture
def untouched(capsule: Path) -> Iterator[None]:
    before = _stamp(capsule)
    yield
    assert _stamp(capsule) == before
    result = runner.invoke(app, ["verify", str(capsule)])
    assert result.exit_code == 0, result.output


def _skips(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if "sealed capsule" in r.getMessage()]


@pytest.mark.usefixtures("untouched")
@pytest.mark.parametrize("name", ["state/audit.jsonl", "new/audit.jsonl"])
def test_the_audit_log_refuses(name: str, capsule: Path) -> None:
    from novafabric.audit._log import AuditLogSealedError

    with pytest.raises(AuditLogSealedError) as refused:
        _append(AuditLog(capsule / name))

    # Callers handle a failed audit write as OSError, and commands a refusal as this.
    assert isinstance(refused.value, OSError)
    assert isinstance(refused.value, SealedCapsuleError)


@pytest.mark.usefixtures("untouched")
def test_an_audit_log_in_a_capsule_can_still_be_read(capsule: Path) -> None:
    assert AuditLog(capsule / "state" / "audit.jsonl").verify() == []


@pytest.mark.usefixtures("untouched")
def test_the_dashboard_audit_log_refuses(
    capsule: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.serve import audit

    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(capsule / "new" / "d.jsonl"))

    with pytest.raises(SealedCapsuleError):
        audit.append(action="a", args={}, cli_equivalent="c", actor_token_fp="f")


@pytest.mark.usefixtures("untouched")
def test_the_alert_audit_warns_once_and_skips(
    capsule: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Alert delivery is audited from whichever process raised the event."""
    from novafabric.events.alerts import AlertRouter, AlertsConfig

    router = AlertRouter(AlertsConfig(audit_log_path=capsule / "state" / "audit.jsonl"))
    event = SimpleNamespace(
        event_id="e",
        type=SimpleNamespace(value="ops.x"),
        severity=None,
        subject=SimpleNamespace(ref="s"),
        payload={},
    )
    result = SimpleNamespace(ok=True, attempts=1, error=None)

    with caplog.at_level(logging.WARNING):
        for _ in range(2):
            router._audit_attempt(SimpleNamespace(endpoint_id="x"), event, result)  # type: ignore[arg-type]

    assert len(_skips(caplog)) == 1, caplog.messages


@pytest.mark.usefixtures("untouched")
@pytest.mark.parametrize("through_a_link", [False, True])
def test_the_replay_event_log_warns_once_and_skips(
    through_a_link: bool,
    capsule: Path,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from novafabric.replay import _child_observer
    from novafabric.replay._contract import ReplayEventLog

    directory = capsule / "state"
    if through_a_link:
        (tmp_path / "link").symlink_to(directory)
        directory = tmp_path / "link"
    getattr(_child_observer, "_say_log_skipped").cache_clear()

    with caplog.at_level(logging.WARNING):
        for cls in (_child_observer.EventLog, ReplayEventLog):
            log = cls(directory / "events.jsonl")
            log.emit("one")
            log.emit("two")

    assert len(_skips(caplog)) == 1, caplog.messages


def test_the_replay_event_log_is_written_elsewhere(tmp_path: Path) -> None:
    from novafabric.replay._child_observer import EventLog

    EventLog(tmp_path / "events.jsonl").emit("one")

    assert '"one"' in (tmp_path / "events.jsonl").read_text()


@pytest.mark.usefixtures("untouched")
def test_the_replay_hook_does_not_log_a_failed_install_into_a_capsule(capsule: Path) -> None:
    from novafabric.replay._engine import _MOCK_HOOK_LOADER

    env = {
        **os.environ,
        "NOVAFABRIC_REPLAY_QUEUE_PATH": "queue.json",
        "NOVAFABRIC_REPLAY_EVENTS_PATH": str(capsule / "state" / "events.jsonl"),
        "NOVAFABRIC_REPLAY_DIVERGENCE_POLICY": "warn",
    }
    code = "import sys\nsys.modules['novafabric'] = None\n" + _MOCK_HOOK_LOADER

    done = subprocess.run(
        [sys.executable, "-I", "-c", code], env=env, capture_output=True, text=True, timeout=60
    )

    assert done.returncode == 0, done.stderr
    assert "sealed capsule" in done.stderr


@pytest.mark.usefixtures("untouched")
def test_replay_does_not_start_with_its_temporary_files_in_a_capsule(
    capsule: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The replayed process would not write its event log there, so it is not run."""
    from novafabric.replay._engine import ReplayEngine

    monkeypatch.setattr(tempfile, "tempdir", str(capsule / "state"))
    ran = tmp_path / "ran"

    code, error = ReplayEngine.__new__(ReplayEngine)._run_mocked_subprocess(
        [sys.executable, "-c", f"open({str(ran)!r}, 'w')"], []
    )

    assert code != 0
    assert error is not None and "sealed capsule" in error["message"]
    assert not ran.exists()


@pytest.mark.usefixtures("untouched")
def test_capture_skips_the_openlineage_file(
    capsule: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from novafabric.lineage._ol_transport import emit_if_configured

    monkeypatch.delenv("OPENLINEAGE_URL", raising=False)
    monkeypatch.setenv("OPENLINEAGE_FILE", str(capsule / "state" / "ol.jsonl"))

    with caplog.at_level(logging.WARNING):
        emit_if_configured([{"eventType": "START"}])
        emit_if_configured([{"eventType": "COMPLETE"}])

    assert len(_skips(caplog)) == 1, caplog.messages


@pytest.mark.usefixtures("untouched")
def test_lineage_emit_refuses_an_openlineage_file_in_a_capsule(
    capsule: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = tmp_path / "run"
    other.mkdir()
    (other / "capsule.yaml").write_text("run_id: r2\nstatus: success\n")
    monkeypatch.delenv("OPENLINEAGE_URL", raising=False)
    monkeypatch.setenv("OPENLINEAGE_FILE", str(capsule / "state" / "ol.jsonl"))

    result = runner.invoke(app, ["lineage", "emit-openlineage", str(other)])

    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert "sealed capsule" in " ".join(result.output.split())


def test_the_observer_reads_a_seal_as_every_other_writer_does(
    capsule: Path, tmp_path: Path
) -> None:
    """The observer cannot import novafabric, so it repeats the walk."""
    from novafabric.capsule._manifest_write import sealed_capsule_containing
    from novafabric.replay._child_observer import _in_sealed_capsule

    (tmp_path / "link").symlink_to(capsule)
    (tmp_path / "dangling" / "x").mkdir(parents=True)
    (tmp_path / "dangling" / ".seal").symlink_to(tmp_path / "nowhere")
    paths = [
        capsule,
        capsule / "state" / "new" / "f",
        tmp_path / "link" / "f",
        tmp_path / "dangling" / "x" / "f",
        tmp_path / "plain" / "f",
    ]

    assert [_in_sealed_capsule(str(p)) for p in paths] == [
        sealed_capsule_containing(p) is not None for p in paths
    ]


@pytest.mark.usefixtures("untouched")
@pytest.mark.parametrize("name", ["state/audit.jsonl", "new/notify.jsonl"])
def test_the_bypass_notification_file_is_skipped_with_one_warning(
    name: str,
    capsule: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from novafabric.promote.bypass_notify import (
        BypassEvent,
        FileBypassNotifier,
        dispatch_bypass_event,
    )

    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    event = BypassEvent(
        event_type="bypass_created", capsule_id="c", bypass_uuid="b", valid_until="2027-01-01"
    )

    with caplog.at_level(logging.WARNING):
        outcome = dispatch_bypass_event(FileBypassNotifier(capsule / name), event)

    # Nothing was delivered, and the record of the bypass says so.
    assert outcome == "failed"
    assert '"outcome":"failed"' in (tmp_path / "audit.jsonl").read_text()
    warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warnings) == 1 and "sealed capsule" in warnings[0], warnings
