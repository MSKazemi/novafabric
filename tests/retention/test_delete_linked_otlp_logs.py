"""Delete and purge take the run's linked OTLP log records with the capsule.

``POST /api/otlp/v1/logs`` files records with a ``novafabric.run_id`` in
``<log store>/runs/<run_id>.jsonl``, outside the capsule. A delete or purge of the
run left the file, body text included, and reported nothing.

Pinned here: the file goes with the capsule; a refused or failed delete keeps both;
a store that may still hold records is named.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.otel.logs_ingest import default_log_store_dir, ingest_otlp_logs_body
from novafabric.retention.actions import SweepExecutor
from novafabric.retention.derived import OTLP_LOG_STORE, not_erased
from novafabric.retention.holds import place_hold
from novafabric.retention.models import (
    Decision,
    PlannedDecision,
    RetentionAction,
    SweepItem,
    SweepOutcome,
)

runner = CliRunner()
RUN = "cap-old"
OTHER = "cap-other"
OLD = datetime.now(tz=timezone.utc) - timedelta(days=400)
TEXT = "patient Jane Roe, diagnosis X"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(h))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    return h


def _capsule(home: Path, name: str = RUN, run_id: str = RUN) -> Path:
    d = home / "capsules" / name
    d.mkdir(parents=True)
    (d / "capsule.yaml").write_text(f"run_id: {run_id}\ncreated_at: '{OLD.isoformat()}'\n")
    return d


def _log(run_id: str) -> Path:
    """One record with a stored body, filed under *run_id* as the route files it."""
    record = {
        "body": {"stringValue": TEXT},
        "attributes": [{"key": "novafabric.run_id", "value": {"stringValue": run_id}}],
    }
    payload = {"resourceLogs": [{"scopeLogs": [{"logRecords": [record]}]}]}
    ingest_otlp_logs_body(json.dumps(payload).encode(), "application/json", store_body=True)
    path = default_log_store_dir() / "runs" / f"{run_id}.jsonl"
    assert TEXT in path.read_text()
    return path


def _cli_delete() -> Any:
    return runner.invoke(app, ["capsule", "delete", RUN, "--registry", "prod", "--force"])


def _purge(cap: Path) -> Any:
    plan = [
        PlannedDecision(
            item=SweepItem(item_id=RUN, created_at=OLD, path=cap),
            binding_id="b",
            matched_binding_ids=["b"],
            action=RetentionAction.PURGE,
            due_at=OLD,
            decision=Decision.DUE,
        )
    ]
    executor = SweepExecutor(registry="prod", principal="t", audit_log=None)
    return executor.execute(plan, dry_run=False)[0]


def test_delete_removes_the_runs_log_records_only(home: Path) -> None:
    _capsule(home)
    mine, other = _log(RUN), _log(OTHER)

    result = _cli_delete()

    assert result.exit_code == 0, result.output
    assert not mine.exists()
    assert other.exists()


def test_purge_removes_the_runs_log_records(home: Path) -> None:
    cap = _capsule(home)
    mine = _log(RUN)

    record = _purge(cap)

    assert record.outcome is SweepOutcome.APPLIED, record.reason
    assert not mine.exists()
    assert OTLP_LOG_STORE not in (record.not_erased or [])


def test_a_manifest_that_names_another_run_keeps_that_runs_log_records(home: Path) -> None:
    """The capsule may be a copy, and the run's own capsule may be in another store."""
    cap = _capsule(home, run_id="run-in-manifest")
    theirs = _log("run-in-manifest")

    result = _cli_delete()

    assert result.exit_code == 4, result.output
    assert OTLP_LOG_STORE in result.output
    assert TEXT in theirs.read_text()
    assert not cap.exists()


def test_a_manifest_that_names_another_run_without_records_names_no_log_store(
    home: Path,
) -> None:
    _capsule(home, run_id="run-in-manifest")
    _log(OTHER)

    assert OTLP_LOG_STORE not in _cli_delete().output


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs permissions that stop us"
)
def test_a_log_store_this_user_cannot_look_into_is_named(home: Path) -> None:
    """Another user's ``runs`` directory must not make every delete fail."""
    cap = _capsule(home)
    runs = _log(OTHER).parent
    runs.chmod(0)

    try:
        result = _cli_delete()
    finally:
        runs.chmod(0o700)

    assert result.exit_code == 4, result.output
    assert OTLP_LOG_STORE in result.output
    assert not cap.exists()


@pytest.mark.parametrize("route", ["dashboard", "v0", "bulk"])
def test_a_delete_route_removes_the_runs_log_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    pytest.importorskip("fastapi")
    from retention.test_delete_routes_clear_rows import RUN as ROUTE_RUN
    from retention.test_delete_routes_clear_rows import _delete, _seed

    capsules = _seed(tmp_path, monkeypatch)
    mine = _log(ROUTE_RUN)

    res = _delete(tmp_path, capsules, route)

    assert res.status_code == 200, res.text
    assert not mine.exists()


def test_records_in_a_configured_log_directory_are_removed(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_OTLP_LOG_DIR", str(tmp_path / "logs"))
    _capsule(home)
    mine = _log(RUN)

    assert _cli_delete().exit_code == 0

    assert mine.parent == tmp_path / "logs" / "runs"
    assert not mine.exists()


def test_a_held_run_keeps_its_log_records(home: Path) -> None:
    cap = _capsule(home)
    mine = _log(RUN)
    place_hold("prod", "litigation", actor="legal")

    assert _cli_delete().exit_code == 1

    assert cap.is_dir()
    assert TEXT in mine.read_text()


def test_a_run_id_another_capsule_keeps_keeps_its_log_records(home: Path) -> None:
    _capsule(home)
    _capsule(home, name="copy", run_id=RUN)
    mine = _log(RUN)

    assert _cli_delete().exit_code == 0

    assert mine.exists()


def test_a_record_file_that_cannot_be_removed_keeps_the_capsule(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cap = _capsule(home)
    mine = _log(RUN)
    real = Path.unlink

    def refuse(self: Path, missing_ok: bool = False) -> None:
        if self == mine:
            raise PermissionError(13, "Permission denied", str(self))
        real(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", refuse)

    result = _cli_delete()

    assert result.exit_code == 1, result.output
    assert cap.is_dir()
    assert mine.exists()


def test_an_unclear_manifest_names_the_log_store(home: Path) -> None:
    """A record may be filed under the run id that the manifest does not give."""
    cap = _capsule(home)
    (cap / "capsule.yaml").write_text("run_id: [\n")
    other = _log("maybe-mine")

    result = _cli_delete()

    assert result.exit_code == 4, result.output
    assert OTLP_LOG_STORE in result.output
    assert other.exists()


def test_a_configured_log_directory_that_is_not_here_is_named(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_OTLP_LOG_DIR", str(tmp_path / "away"))

    assert OTLP_LOG_STORE in not_erased()


def test_no_log_store_is_not_named(home: Path) -> None:
    assert OTLP_LOG_STORE not in not_erased()
