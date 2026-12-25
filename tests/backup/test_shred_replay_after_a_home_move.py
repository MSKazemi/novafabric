"""A restore after the home was moved still finds the receipts of its shreds.

The audit log records the absolute path of each erasure receipt. A set taken before a shred
carries no copy of it, so after a move the receipt is only in the home the deployment now
uses. A record names no subject, so a receipt from there must list the record's capsule and
must not be claimed by a second shred of the same file name; otherwise nothing is guessed.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.audit import AuditEventType, AuditLog
from novafabric.backup import create_backup, restore_backup
from novafabric.backup.models import RestoreStepResult
from novafabric.cli.main import app
from novafabric.pii.dek import DEKStore
from novafabric.pii.envelope import subject_ref
from novafabric.retention.actions import SweepExecutor
from novafabric.retention.models import RetentionBinding, SweepItem
from novafabric.retention.sweep import HoldContext, plan_sweep

PEPPER = b"moved-home-pepper"
SHRED = RetentionBinding.model_validate(
    {"id": "all", "match": {"age": "PT0S"}, "window": "PT0S", "action": "crypto-shred"}
)


@pytest.fixture()
def first_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from novafabric.registry.store import get_connection, init_schema

    monkeypatch.setattr("novafabric.backup.create.load_signing_profile", lambda: None)
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    home = tmp_path / "first"
    (home / "capsules").mkdir(parents=True)
    conn = get_connection(home / "registry.db")
    init_schema(conn)
    conn.close()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    return home


def _capture(home: Path, subject: str = "subj") -> None:
    store = DEKStore(home / "dek.db")
    store.get_or_create_dek(subject)
    store.close()


def _key(home: Path, subject: str = "subj") -> str | None:
    conn = sqlite3.connect(home / "dek.db")
    try:
        row = conn.execute(
            "SELECT dek_hex FROM data_subject_deks WHERE subject_id = ?", (subject,)
        ).fetchone()
    finally:
        conn.close()
    return row[0] if row else None


def _sweep(
    home: Path, *runs: str, subject: str = "subj", log: str = "audit.jsonl", by_id: bool = False
) -> None:
    """One ``nova retention apply`` over the capsules *runs*, which all carry *subject*.

    They name it by HMAC, or *by_id* as ``metadata.pii_subject_id``.
    """
    created = datetime.now(timezone.utc) - timedelta(days=1)
    items = [
        SweepItem(
            item_id=run,
            created_at=created,
            pii_subject_id=subject if by_id else None,
            pii_subject_refs=[] if by_id else [subject_ref(PEPPER, subject)],
        )
        for run in runs
    ]
    store = DEKStore(home / "dek.db")
    try:
        SweepExecutor(
            registry="reg", principal="test",
            audit_log=AuditLog(home.parent / log), dek_store=store,
            receipt_dir=home / "evidence" / "erasure", retention_months=0, pepper=PEPPER,
        ).execute(plan_sweep(items, [SHRED], HoldContext()), dry_run=False)
    finally:
        store.close()


def _move(home: Path, name: str, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Move the deployment to another directory, as an operator does."""
    moved = home.parent / name
    home.rename(moved)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(moved))
    return moved


def _backup(home: Path) -> Path:
    return create_backup(home.parent / "set.tar.gz", home=home).archive_path


def _restore(archive: Path, target: Path) -> tuple[bool, RestoreStepResult]:
    result = restore_backup(
        archive, home=target, force=True, decision_log_path=archive.parent / "audit.jsonl"
    )
    return result.ok, next(s for s in result.steps if s.name == "crypto-shred-replay")


@pytest.mark.parametrize("moves", [("second",), ("second", "third")], ids=["one", "two"])
def test_a_set_from_before_the_shred_is_shredded_again_after_a_move(
    first_home: Path, monkeypatch: pytest.MonkeyPatch, moves: tuple[str, ...]
) -> None:
    _capture(first_home)
    archive = _backup(first_home)
    _sweep(first_home, "run-one", "run-two")
    home = first_home
    for name in moves:
        home = _move(home, name, monkeypatch)
    target = home.parent / "restored"

    ok, replay = _restore(archive, target)

    assert replay.ok, replay.detail
    assert ok
    assert _key(target) is None


def _reasons(home: Path) -> list[str | None]:
    """The reasons of the shred records in the deployment's log, oldest first."""
    entries = AuditLog(home.parent / "audit.jsonl").select([AuditEventType.RETENTION_ACTION])
    return [e["details"].get("reason") for e in entries]


def _edit_receipt(home: Path, **changes: object) -> None:
    receipt = home / "evidence" / "erasure" / "run-one.receipt.json"
    body = json.loads(receipt.read_text(encoding="utf-8"))
    body.update(changes)
    receipt.write_text(json.dumps(body), encoding="utf-8")


class _Killed(BaseException):
    pass


def test_a_receipt_written_late_is_found_after_two_moves(
    first_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _capture(first_home)
    archive = _backup(first_home)

    def killed(*_: object, **__: object) -> None:
        raise _Killed

    with pytest.MonkeyPatch.context() as dying:
        dying.setattr(SweepExecutor, "_shredded", killed)
        with pytest.raises(_Killed):
            _sweep(first_home, "run-one")
    second = _move(first_home, "second", monkeypatch)
    _sweep(second)  # records the shred that was cut off, with its receipt
    third = _move(second, "third", monkeypatch)
    target = third.parent / "restored"

    ok, replay = _restore(archive, target)

    assert replay.ok, replay.detail
    assert ok
    assert _key(target) is None


@pytest.mark.parametrize("cut_off", [False, True], ids=["receipt", "late-receipt"])
@pytest.mark.parametrize(
    "moves",
    [("second",), ("second", "third"), ("second", "third", "fourth")],
    ids=["one", "two", "three"],
)
def test_a_sweep_after_each_move_does_not_stop_the_replay(
    first_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    moves: tuple[str, ...],
    cut_off: bool,
) -> None:
    """A nightly sweep goes on after a move and logs that the key is gone, at the new path."""
    _capture(first_home)
    archive = _backup(first_home)
    if cut_off:

        def killed(*_: object, **__: object) -> None:
            raise _Killed

        with pytest.MonkeyPatch.context() as dying:
            dying.setattr(SweepExecutor, "_shredded", killed)
            with pytest.raises(_Killed):
                _sweep(first_home, "run-one")
    else:
        _sweep(first_home, "run-one")
    home = first_home
    for name in moves:
        home = _move(home, name, monkeypatch)
        if name != "fourth":  # the last move has had no sweep yet
            _sweep(home, "run-one")
    assert _reasons(first_home)[-1] == "already_shredded"
    target = home.parent / "restored"

    result = CliRunner().invoke(app, ["restore", str(archive), "--home", str(target), "--force"])

    assert result.exit_code == 0, result.output
    assert _key(target) is None


def _lose_the_shred_and_keep_the_sibling(home: Path, subject: str) -> None:
    """One sweep shreds *subject* over two capsules; the log has only the second record."""
    _sweep(home, "run-one", "run-two", subject=subject, log="lost.jsonl")
    _, sibling = AuditLog(home.parent / "lost.jsonl").select([AuditEventType.RETENTION_ACTION])
    assert sibling["details"]["reason"] == "already_shredded"
    AuditLog(home.parent / "audit.jsonl").append(
        event_type=AuditEventType.RETENTION_ACTION, actor="test", resource_id="run-two",
        details=sibling["details"],
    )


def test_the_present_homes_receipt_does_not_answer_for_another_deployments_sibling(
    first_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The log lacks the shred of this deployment; another one shredded the same capsule name.

    The record of the sibling capsule names the receipt of the lost shred. The receipt of that
    name in the other deployment says nothing of this one, wherever a copy of it is.
    """
    _capture(first_home, "own-subject")
    archive = _backup(first_home)
    _lose_the_shred_and_keep_the_sibling(first_home, "own-subject")
    other = first_home.parent / "other"
    other.mkdir()
    _capture(other, "other-subject")
    _sweep(other, "run-one", subject="other-subject")
    first_home.rename(first_home.parent / "elsewhere")
    monkeypatch.setenv("NOVAFABRIC_HOME", str(other))
    target = first_home.parent / "restored"

    for copy_the_other_receipt in (False, True):
        if copy_the_other_receipt:
            shutil.copytree(
                other / "evidence" / "erasure", target / "evidence" / "erasure", dirs_exist_ok=True
            )

        ok, replay = _restore(archive, target)

        assert not ok and not replay.ok, replay.detail
        assert "1 record(s) unresolvable" in replay.detail
        assert _key(target, "own-subject") is not None  # kept, and the restore says so


def test_another_deployments_older_shred_of_the_subject_does_not_keep_the_key(
    first_home: Path,
) -> None:
    """Both use one subject name, and the other shredded before this key was made."""
    other = first_home.parent / "other"
    other.mkdir()
    _capture(other)
    _sweep(other, "run-one")
    _capture(first_home)
    archive = _backup(first_home)
    _lose_the_shred_and_keep_the_sibling(first_home, "subj")
    target = first_home.parent / "restored"

    ok, replay = _restore(archive, target)

    assert not ok and not replay.ok, replay.detail
    assert _key(target) is not None


def test_a_key_that_a_later_sweep_found_gone_is_not_called_newer(first_home: Path) -> None:
    """Two deployments installed at one path: the logged path of the sibling is the other's."""
    _capture(first_home)
    _sweep(first_home, "run-one")  # the other deployment, at this path
    other = first_home.parent / "other"
    first_home.rename(other)
    (first_home / "capsules").mkdir(parents=True)
    shutil.copy(other / "registry.db", first_home / "registry.db")
    _capture(first_home)
    archive = _backup(first_home)
    _lose_the_shred_and_keep_the_sibling(first_home, "subj")
    first_home.rename(first_home.parent / "elsewhere")
    other.rename(first_home)  # restored on the other deployment's host
    target = first_home.parent / "restored"

    ok, replay = _restore(archive, target)

    assert not ok and not replay.ok, replay.detail
    assert "found no key" in replay.detail
    assert _key(target) is not None


@pytest.mark.parametrize("erased", [False, True], ids=["in-use", "erased-by-hand"])
def test_a_key_made_after_the_sweeps_is_judged_by_what_came_after_it(
    first_home: Path, erased: bool
) -> None:
    """Records that found no key before it was made say nothing of it; an erasure does."""
    _capture(first_home)
    _sweep(first_home, "run-one", "run-two")
    _capture(first_home)
    archive = _backup(first_home)
    if erased:
        done = CliRunner().invoke(app, ["pii", "erase", "subj", "--retention-months", "0"])
        assert done.exit_code == 0, done.output
        _sweep(first_home, "run-one")
        assert _reasons(first_home)[-1] == "already_shredded"
    target = first_home.parent / "restored"

    ok, replay = _restore(archive, target)

    assert ok and replay.ok, replay.detail
    assert (_key(target) is None) is erased


def test_without_the_receipts_it_names_the_home_and_copying_them_there_is_enough(
    first_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _capture(first_home)
    archive = _backup(first_home)
    _sweep(first_home, "run-one")
    elsewhere = first_home.parent / "elsewhere"
    first_home.rename(elsewhere)
    target = first_home.parent / "restored"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(target))  # nothing says where the home went

    ok, replay = _restore(archive, target)

    assert not ok and not replay.ok
    assert _key(target) is not None
    assert str(target / "evidence" / "erasure") in replay.detail
    assert "may still hold" in replay.detail

    shutil.copytree(
        elsewhere / "evidence" / "erasure", target / "evidence" / "erasure", dirs_exist_ok=True
    )
    ok, replay = _restore(archive, target)

    assert replay.ok, replay.detail
    assert ok
    assert _key(target) is None


def test_a_receipt_that_another_shred_also_names_is_not_taken_from_the_new_home(
    first_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two subjects under one capsule name: the one in the new home proves nothing of the first."""
    _capture(first_home, "first-subject")
    _capture(first_home, "other-subject")
    archive = _backup(first_home)
    _sweep(first_home, "run-one", subject="first-subject")
    elsewhere = first_home.parent / "elsewhere"
    first_home.rename(elsewhere)
    second = first_home.parent / "second"
    second.mkdir()
    _capture(second, "other-subject")
    monkeypatch.setenv("NOVAFABRIC_HOME", str(second))
    _sweep(second, "run-one", subject="other-subject")
    target = first_home.parent / "restored"

    ok, replay = _restore(archive, target)

    assert not ok and not replay.ok, replay.detail
    assert "unresolvable" in replay.detail
    assert _key(target, "first-subject") is not None


def test_a_receipt_in_the_new_home_that_does_not_list_the_capsule_is_not_used(
    first_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _capture(first_home)
    archive = _backup(first_home)
    _sweep(first_home, "run-one")
    second = _move(first_home, "second", monkeypatch)
    receipt = second / "evidence" / "erasure" / "run-one.receipt.json"
    body = json.loads(receipt.read_text(encoding="utf-8"))
    body["capsule_ids_affected"] = ["run-of-someone-else"]
    receipt.write_text(json.dumps(body), encoding="utf-8")
    target = second.parent / "restored"

    ok, replay = _restore(archive, target)

    assert not ok and not replay.ok, replay.detail
    assert _key(target) is not None


@pytest.mark.parametrize("days", [-1, 1], ids=["older", "newer"])
def test_a_receipt_of_another_moment_is_not_taken_from_the_new_home(
    first_home: Path, monkeypatch: pytest.MonkeyPatch, days: int
) -> None:
    """Another deployment can have a capsule of the same name; its shred was at another time."""
    _capture(first_home)
    archive = _backup(first_home)
    _sweep(first_home, "run-one")
    second = _move(first_home, "second", monkeypatch)
    receipt = second / "evidence" / "erasure" / "run-one.receipt.json"
    body = json.loads(receipt.read_text(encoding="utf-8"))
    erased = datetime.fromisoformat(body["erased_at"].replace("Z", "+00:00"))
    body["erased_at"] = (erased + timedelta(days=days)).isoformat()
    receipt.write_text(json.dumps(body), encoding="utf-8")
    target = second.parent / "restored"

    ok, replay = _restore(archive, target)

    assert not ok and not replay.ok, replay.detail
    assert _key(target) is not None


def test_a_later_sweep_that_found_the_key_gone_is_replayed_with_the_shred(
    first_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _capture(first_home)
    archive = _backup(first_home)
    _sweep(first_home, "run-one")
    _sweep(first_home, "run-one")
    assert _reasons(first_home)[-1] == "already_shredded"
    second = _move(first_home, "second", monkeypatch)
    target = second.parent / "restored"

    ok, replay = _restore(archive, target)

    assert ok and replay.ok, replay.detail
    assert _key(target) is None


def test_an_old_receipt_of_another_deployment_does_not_answer_for_a_key_found_gone(
    first_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The record of the later sweep must not take what the shred's own record refuses."""
    _capture(first_home, "first-subject")
    _capture(first_home, "other-subject")
    archive = _backup(first_home)
    other = first_home.parent / "other"
    other.mkdir()
    shutil.copy(first_home / "dek.db", other / "dek.db")
    _sweep(other, "run-one", subject="other-subject", log="other.jsonl")
    long_ago = datetime.now(timezone.utc) - timedelta(days=30)
    _edit_receipt(other, erased_at=long_ago.isoformat())
    _sweep(first_home, "run-one", subject="first-subject")
    _sweep(first_home, "run-one", subject="first-subject")
    assert _reasons(first_home)[-1] == "already_shredded"
    first_home.rename(first_home.parent / "elsewhere")
    monkeypatch.setenv("NOVAFABRIC_HOME", str(other))
    target = first_home.parent / "restored"

    ok, replay = _restore(archive, target)

    assert _key(target, "other-subject") is not None, replay.detail
    assert _key(target, "first-subject") is not None
    assert not ok and not replay.ok, replay.detail
    assert "2 record(s) unresolvable" in replay.detail


def test_a_key_found_gone_needs_the_record_of_its_shred(
    first_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _capture(first_home)
    archive = _backup(first_home)
    _sweep(first_home, "run-one", log="lost.jsonl")  # the shred itself is not in the log
    _sweep(first_home, "run-one")
    assert _reasons(first_home) == ["already_shredded"]
    second = _move(first_home, "second", monkeypatch)
    target = second.parent / "restored"

    ok, replay = _restore(archive, target)

    assert not ok and not replay.ok, replay.detail
    assert _key(target) is not None


@pytest.mark.parametrize(
    "changes",
    [
        {"dek_fingerprint": "sha256:" + "0" * 64},
        {"dek_fingerprint": None},
        {"subject_id": "nobody"},
    ],
    ids=["another-key", "no-fingerprint", "another-subject"],
)
def test_a_receipt_from_the_new_home_must_name_the_key(
    first_home: Path, monkeypatch: pytest.MonkeyPatch, changes: dict[str, object]
) -> None:
    _capture(first_home)
    archive = _backup(first_home)
    _sweep(first_home, "run-one")
    second = _move(first_home, "second", monkeypatch)
    _edit_receipt(second, **changes)
    target = second.parent / "restored"

    ok, replay = _restore(archive, target)

    assert not ok and not replay.ok, replay.detail
    assert "does not name a key" in replay.detail
    assert "may still hold" in replay.detail
    assert _key(target) is not None


def test_a_record_that_a_moved_aside_log_repeats_is_replayed_once(
    first_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _capture(first_home)
    archive = _backup(first_home)
    _sweep(first_home, "run-one")
    second = _move(first_home, "second", monkeypatch)
    target = second.parent / "restored"
    aside = target / ".pre-restore-earlier" / "external" / "audit"
    aside.mkdir(parents=True)
    shutil.copy(second.parent / "audit.jsonl", aside / "audit.jsonl")

    ok, replay = _restore(archive, target)

    assert ok and replay.ok, replay.detail
    assert "2 applied crypto-shred record(s)" in replay.detail
    assert _key(target) is None


def _shred_twice_and_lose_the_second_record(home: Path, *, by_id: bool) -> Path:
    """Shred, capture again, back up, shred again unlogged, sweep the capsule once more."""
    _capture(home)
    _sweep(home, "run-one", by_id=by_id)
    _capture(home)
    archive = _backup(home)
    _sweep(home, "run-one", log="lost.jsonl", by_id=by_id)
    _sweep(home, "run-one", by_id=by_id)
    assert _reasons(home) == [None, "already_shredded"]
    return archive


@pytest.mark.parametrize("by_id", [False, True], ids=["by-hmac", "by-id"])
@pytest.mark.parametrize("home_after", ["moved", "lost"])
def test_a_shred_that_the_log_lost_does_not_bring_its_key_back(
    first_home: Path, monkeypatch: pytest.MonkeyPatch, home_after: str, by_id: bool
) -> None:
    """The later sweep found no key after the set's key was made, so that key was destroyed.

    The receipt in the set is the first shred's, and on its own calls the key newer.
    """
    archive = _shred_twice_and_lose_the_second_record(first_home, by_id=by_id)
    if home_after == "moved":
        _move(first_home, "second", monkeypatch)
        target = first_home.parent / "restored"
    else:  # the host is lost, and the set is restored at the same path
        shutil.rmtree(first_home)
        target = first_home

    ok, replay = _restore(archive, target)

    assert not ok and not replay.ok, replay.detail
    assert "found no key" in replay.detail
    assert "newer key(s) kept" not in replay.detail
    assert _key(target) is not None


def test_the_other_capsule_of_a_shred_by_id_shows_a_restore_nothing(
    first_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The limit the restore guide states: the receipt is of the first capsule only."""
    _capture(first_home)
    _sweep(first_home, "run-one", "run-two", by_id=True)
    _capture(first_home)
    archive = _backup(first_home)
    _sweep(first_home, "run-one", "run-two", by_id=True, log="lost.jsonl")
    _sweep(first_home, "run-two", by_id=True)
    assert _reasons(first_home) == [None, "no_dek", "no_dek"]
    target = _move(first_home, "second", monkeypatch).parent / "restored"

    ok, replay = _restore(archive, target)

    assert ok and replay.ok, replay.detail
    assert _key(target) is not None


def test_a_key_made_after_a_later_sweep_is_kept_after_a_move(
    first_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _capture(first_home)
    _sweep(first_home, "run-one")
    _sweep(first_home, "run-one")
    _capture(first_home)
    archive = _backup(first_home)
    newer = _key(first_home)
    second = _move(first_home, "second", monkeypatch)
    target = second.parent / "restored"

    ok, replay = _restore(archive, target)

    assert ok and replay.ok, replay.detail
    assert "1 newer key(s) kept" in replay.detail
    assert _key(target) == newer
