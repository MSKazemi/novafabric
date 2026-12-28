"""A legal hold placed while a delete or purge runs is never accepted and then ignored.

The holds were read once before the destructive step, and hold placement shared no
lock with deletion: ``hold create`` reported success and the capsule was removed
right after.

Pinned here, for ``nova capsule delete``, a retention purge and the delete routes:

* a hold placed after the checks and before the removal starts is honoured;
* a placement made while the removal runs returns only after it, and says so, also
  from a process with another home whose registries are beside the capsule store;
* when the lock cannot be taken, nothing is deleted and no hold is placed.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from typer.testing import CliRunner

from novafabric.audit import AuditLog
from novafabric.cli.main import app
from novafabric.metadata_store import run_delete
from novafabric.metadata_store.sqlite import SQLiteMetadataStore
from novafabric.retention import holds
from novafabric.retention.actions import SweepExecutor
from novafabric.retention.holds import (
    WAITED_FOR_DELETE,
    active_hold_ids,
    canonical_holds_root,
    capsule_base_holds_roots,
    deletion_guard,
    place_hold,
)
from novafabric.retention.models import (
    Decision,
    PlannedDecision,
    RetentionAction,
    SweepItem,
    SweepOutcome,
)
from novafabric.server import capsule_delete

pytest.importorskip("fcntl")

runner = CliRunner()
RUN = "cap-old"
OLD = datetime.now(tz=timezone.utc) - timedelta(days=400)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(h))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    return h


def _capsule(home: Path) -> Path:
    d = home / "capsules" / RUN
    d.mkdir(parents=True)
    (d / "capsule.yaml").write_text(f"run_id: {RUN}\ncreated_at: '{OLD.isoformat()}'\n")
    return d


class _Placement:
    """``place_hold`` in another thread; its lock is a file lock, as for a process."""

    def __init__(self, home: Path | None = None) -> None:
        self.home = home
        self.warnings: list[str] = []
        self.error: BaseException | None = None
        self.done = threading.Event()
        self.returned_early = False
        self._thread = threading.Thread(target=self._place, daemon=True)

    def _place(self) -> None:
        if self.home is not None:
            _elsewhere.registries = self.home / "registries"
        try:
            place_hold("prod", "litigation", actor="legal", warn=self.warnings.append)
        except BaseException as exc:  # noqa: BLE001 — reported by the test
            self.error = exc
        finally:
            self.done.set()

    def start(self) -> None:
        self._thread.start()
        self.returned_early = self.done.wait(timeout=1.0)

    def finish(self) -> None:
        assert self.done.wait(timeout=30), "the placement never returned"
        assert self.error is None, self.error


_elsewhere = threading.local()


def _place_during_the_removal(
    monkeypatch: pytest.MonkeyPatch, home: Path | None = None
) -> _Placement:
    """Place a hold just before the capsule is moved aside, from *home* if given."""
    placement = _Placement(home)
    own_root = holds.canonical_holds_root
    # One process has one environment, so the other process's home is set per thread.
    monkeypatch.setattr(
        holds, "canonical_holds_root", lambda: getattr(_elsewhere, "registries", own_root())
    )
    real = capsule_delete._move_to_tombstone

    def move(*args: Any, **kwargs: Any) -> Any:
        placement.start()
        return real(*args, **kwargs)

    monkeypatch.setattr(capsule_delete, "_move_to_tombstone", move)
    return placement


def _place_after_the_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Place a hold when the caller's checks have passed, before the delete."""
    real = capsule_delete.execute_delete

    def hold_then_delete(*args: Any, **kwargs: Any) -> Any:
        place_hold("prod", "litigation", actor="legal")
        return real(*args, **kwargs)

    monkeypatch.setattr(capsule_delete, "execute_delete", hold_then_delete)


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


def test_cli_delete_refuses_a_hold_placed_after_its_checks(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cap = _capsule(home)
    _place_after_the_checks(monkeypatch)

    result = _cli_delete()

    assert result.exit_code == 1, result.output
    assert "Deletion blocked" in result.output
    assert cap.is_dir()


def test_cli_delete_makes_a_placement_wait_for_the_removal(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cap = _capsule(home)
    placement = _place_during_the_removal(monkeypatch)

    result = _cli_delete()
    placement.finish()

    assert result.exit_code == 0, result.output
    assert not cap.exists()
    assert not placement.returned_early, "the hold was accepted for a capsule then removed"
    assert WAITED_FOR_DELETE in placement.warnings
    assert active_hold_ids()


def test_a_purge_keeps_a_capsule_held_after_its_checks(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cap = _capsule(home)
    _place_after_the_checks(monkeypatch)

    record = _purge(cap)

    assert record.outcome is SweepOutcome.SKIPPED, record.reason
    assert (record.reason or "").startswith("legal_hold_active")
    assert cap.is_dir()


def test_a_purge_makes_a_placement_wait_for_the_removal(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cap = _capsule(home)
    placement = _place_during_the_removal(monkeypatch)

    record = _purge(cap)
    placement.finish()

    assert record.outcome is SweepOutcome.APPLIED, record.reason
    assert not cap.exists()
    assert not placement.returned_early
    assert WAITED_FOR_DELETE in placement.warnings


@pytest.mark.parametrize("route", ["dashboard", "v0", "bulk"])
def test_a_delete_route_refuses_a_hold_placed_after_its_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    pytest.importorskip("fastapi")
    from retention.test_delete_routes_clear_rows import RUN as ROUTE_RUN
    from retention.test_delete_routes_clear_rows import _delete, _seed

    capsules = _seed(tmp_path, monkeypatch)
    _place_after_the_checks(monkeypatch)

    res = _delete(tmp_path, capsules, route)

    if route == "bulk":
        assert res.json()["results"][0]["outcome"] == "held", res.text
    else:
        assert res.status_code == 409, res.text
        assert "legal_hold_active" in res.text
    assert (capsules / ROUTE_RUN).is_dir()


@pytest.mark.parametrize("route", ["dashboard", "v0", "bulk"])
def test_a_delete_route_makes_a_placement_wait_for_the_removal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    pytest.importorskip("fastapi")
    from retention.test_delete_routes_clear_rows import RUN as ROUTE_RUN
    from retention.test_delete_routes_clear_rows import _delete, _seed

    capsules = _seed(tmp_path, monkeypatch)
    placement = _place_during_the_removal(monkeypatch)

    res = _delete(tmp_path, capsules, route)
    placement.finish()

    assert res.status_code == 200, res.text
    assert not (capsules / ROUTE_RUN).exists()
    assert not placement.returned_early


def test_the_ledger_says_when_the_hold_took_effect(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _capsule(home)
    placement = _place_during_the_removal(monkeypatch)
    removed_at: list[datetime] = []
    real_rmtree = capsule_delete.shutil.rmtree

    def rmtree(*args: Any, **kwargs: Any) -> None:
        removed_at.append(datetime.now(tz=timezone.utc))
        real_rmtree(*args, **kwargs)

    monkeypatch.setattr(capsule_delete.shutil, "rmtree", rmtree)

    assert _cli_delete().exit_code == 0
    placement.finish()

    (record,) = holds.read_holds("prod")
    assert datetime.fromisoformat(record.created_at) >= removed_at[0]


def test_a_waiting_placement_is_not_overtaken_by_a_new_delete(home: Path) -> None:
    order: list[str] = []
    placement = _Placement()

    def _second_delete() -> None:
        with deletion_guard():
            order.append("held" if active_hold_ids() else "not held")

    second = threading.Thread(target=_second_delete, daemon=True)
    with deletion_guard():
        placement.start()
        second.start()
        second.join(timeout=1.0)
        assert second.is_alive(), "a delete started past a waiting placement"
    placement.finish()
    second.join(timeout=30)

    assert order == ["held"]


def test_two_deletes_do_not_wait_for_each_other(home: Path) -> None:
    entered = threading.Event()

    def _other() -> None:
        with deletion_guard():
            entered.set()

    with deletion_guard():
        threading.Thread(target=_other, daemon=True).start()
        assert entered.wait(timeout=30)


def _break_the_lock() -> None:
    """A directory under the lock's name: it cannot be opened for writing."""
    (canonical_holds_root() / ".delete.lock").mkdir(parents=True)


@pytest.mark.parametrize("delete", [lambda cap: _cli_delete(), _purge], ids=["cli", "purge"])
def test_nothing_is_deleted_when_the_lock_cannot_be_taken(
    home: Path, delete: Callable[[Path], Any]
) -> None:
    cap = _capsule(home)
    _break_the_lock()

    delete(cap)

    assert cap.is_dir()


def test_no_hold_is_reported_placed_when_the_lock_cannot_be_taken(home: Path) -> None:
    _break_the_lock()

    with pytest.raises(OSError):
        place_hold("prod", "litigation", actor="legal")

    assert not holds.read_holds("prod")


def test_an_index_delete_makes_a_placement_wait(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("NOVAFABRIC_API_WORKERS", raising=False)
    with pytest.warns(UserWarning):
        store = SQLiteMetadataStore(db_path=tmp_path / "meta.db")
    store.bootstrap()
    tenant, run_id = uuid4(), uuid4()
    store.register_run(run_id, tenant, event_type="run.started", started_at="2026-10-01T00:00:00Z")
    capsules = home / "capsules"
    capsules.mkdir(parents=True)
    placement = _Placement()
    real = run_delete._delete_rows

    def delete_rows(*args: Any) -> Any:
        placement.start()
        return real(*args)

    monkeypatch.setattr(run_delete, "_delete_rows", delete_rows)

    report = run_delete.delete_runs(
        store,
        tenant,
        [run_id],
        capsule_dir=capsules,
        actor="a",
        audit_log=AuditLog(tmp_path / "index-audit.jsonl"),
    )
    placement.finish()

    assert report.deleted == [str(run_id)]
    assert not placement.returned_early


def test_the_backup_leaves_the_delete_locks_out(home: Path, tmp_path: Path) -> None:
    from novafabric.backup.coverage import _collect_registries
    from novafabric.backup.models import BackupMember

    place_hold("prod", "litigation", actor="legal")
    names: list[str] = []

    def member(path: Path, name: str, **kwargs: Any) -> BackupMember:
        names.append(name)
        return BackupMember.model_construct(path=name)

    _collect_registries(home, tmp_path / "stage", member)

    assert "registries/prod/holds.jsonl" in names
    assert not [n for n in names if ".delete" in n]


def test_a_hold_from_another_home_waits_for_the_removal(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its ledger beside the store is read by the delete, so it must not be passed by."""
    other = tmp_path / "other-home"
    cap = _capsule(other)  # its registries do not exist yet
    placement = _place_during_the_removal(monkeypatch, other)

    record = _purge(cap)
    placement.finish()

    assert record.outcome is SweepOutcome.APPLIED, record.reason
    assert not placement.returned_early, "the hold was accepted for a capsule then removed"
    assert WAITED_FOR_DELETE in placement.warnings


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs permissions that stop us"
)
def test_a_read_only_directory_beside_the_store_does_not_stop_a_delete(
    home: Path, tmp_path: Path
) -> None:
    mount = tmp_path / "mount"
    cap = _capsule(mount)
    mount.chmod(0o500)

    try:
        record = _purge(cap)
    finally:
        mount.chmod(0o700)

    assert record.outcome is SweepOutcome.APPLIED, record.reason
    assert not (mount / "registries").exists()


def test_a_delete_makes_nothing_in_another_users_directory(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = tmp_path / "theirs" / "capsules"
    store.mkdir(parents=True)
    someone_else = os.geteuid() + 1
    monkeypatch.setattr(os, "geteuid", lambda: someone_else)

    with deletion_guard(capsule_base_holds_roots(store), store=store):
        pass

    assert not (store.parent / "registries").exists()


def test_a_delete_makes_nothing_inside_the_capsule_store(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = tmp_path / "srv" / "capsules"
    store.mkdir(parents=True)
    monkeypatch.chdir(store)  # written as ".", "beside" as written is the store itself

    with deletion_guard(capsule_base_holds_roots(Path(".")), store=Path(".")):
        pass

    assert not (store / "registries").exists()
    assert (store.parent / "registries" / ".delete.lock").is_file()


def test_the_backup_does_not_take_delete_locks_for_a_ledger(
    home: Path, tmp_path: Path
) -> None:
    from novafabric.backup import create_backup

    (Path.cwd() / ".novafabric").mkdir()
    with deletion_guard():
        pass
    assert (Path.cwd() / ".novafabric" / "registries" / ".delete.lock").is_file()
    home.mkdir(exist_ok=True)
    sqlite3.connect(home / "registry.db").close()  # a local backup needs one

    result = create_backup(tmp_path / "set.tar.gz", home=home)

    rows = {c.component: c.status for c in result.manifest.coverage}
    assert rows["legacy-holds"] == "absent"
