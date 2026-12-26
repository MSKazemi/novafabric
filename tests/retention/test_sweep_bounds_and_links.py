"""The sweep follows no link out of a capsule, and its row reads can be stopped."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

from novafabric.retention.actions import SweepExecutor
from novafabric.retention.holds import active_hold_ids
from novafabric.retention.models import RetentionBinding
from novafabric.retention.sweep import HoldContext, load_bindings, plan_sweep, scan_capsules
from novafabric.retention.worm_state import read_worm_locks

RUN = "01HZZZZZZZZZZZZZZZZZZZZZZA"


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nova"))


def test_bindings_that_are_no_list_are_a_malformed_policy(tmp_path: Path) -> None:
    policy = tmp_path / "retention-policy.yaml"
    policy.write_text("bindings: 5\n")

    with pytest.raises(ValueError, match="not a list"):
        load_bindings(policy)


def test_a_linked_expiry_marker_is_never_written_through(tmp_path: Path) -> None:
    capsule = tmp_path / "capsules" / RUN
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(
        yaml.safe_dump({"run_id": RUN, "created_at": "2026-01-01T00:00:00Z"})
    )
    outside = tmp_path / "outside.json"
    (capsule / "retention-expired.json").symlink_to(outside)
    binding = RetentionBinding.model_validate(
        {"id": "expire-old", "match": {"age": "P1D"}, "window": "P1D", "action": "expire-metadata"}
    )

    [item] = scan_capsules(tmp_path / "capsules").items
    assert item.expired, "an entry of that name is there, wherever it points"

    # A plan made before the link appeared still marks it due.
    plan = plan_sweep(
        [item.model_copy(update={"expired": False})],
        [binding],
        HoldContext(),
        datetime.now(timezone.utc),
    )
    [record] = SweepExecutor(registry="records", principal="t", audit_log=None).execute(
        plan, dry_run=False
    )

    assert record.reason == "already_expired"
    assert not outside.exists()


def _stop() -> None:
    raise TimeoutError


def test_the_rows_of_a_worm_database_are_checked(tmp_path: Path) -> None:
    database = sqlite3.connect(tmp_path / "worm.db")
    database.execute("CREATE TABLE worm_capsules (capsule_id TEXT, data BLOB, locked_until TEXT)")
    database.execute(
        "INSERT INTO worm_capsules VALUES (?, ?, ?)", (RUN, b"", "2999-01-01T00:00:00+00:00")
    )
    database.commit()
    database.close()

    with pytest.raises(TimeoutError):  # not "the database cannot be read"
        read_worm_locks([tmp_path / "worm.db"], check=_stop)


def test_the_lines_of_a_hold_ledger_are_checked(tmp_path: Path) -> None:
    registry = tmp_path / "nova" / "registries" / "records"
    registry.mkdir(parents=True)
    (registry / "holds.jsonl").write_text(
        json.dumps({"hold_id": "hold-1", "registry": "records", "released_at": None}) + "\n"
    )

    with pytest.raises(TimeoutError):
        active_hold_ids("records", check=_stop)
    assert active_hold_ids("records") == ["hold-1"]
