"""A restore after the home was moved still finds the receipts of its shreds.

The audit log records the absolute path of each erasure receipt. A set taken before a shred
carries no copy of it, so after a move the receipt is only in the home the deployment now
uses. A record names no subject, so a receipt from there must list the record's capsule and
must not be claimed by a second shred of the same file name; otherwise nothing is guessed.
"""

from __future__ import annotations

import contextlib
import errno
import io
import json
import os
import shlex
import shutil
import sqlite3
import subprocess
import sys
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import IO

import pytest
from typer.testing import CliRunner

from novafabric.audit import AuditEventType, AuditLog
from novafabric.backup import create_backup, restore_backup
from novafabric.backup.models import RestoreStepResult
from novafabric.backup.restore import RestoreError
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


@pytest.mark.parametrize("by_id", [False, True], ids=["by-hmac", "by-id"])
@pytest.mark.parametrize("erased", [False, True], ids=["in-use", "erased-by-hand"])
def test_a_key_made_after_the_sweeps_is_judged_by_what_came_after_it(
    first_home: Path, erased: bool, by_id: bool
) -> None:
    """Records that found no key before it was made say nothing of it; an erasure does."""
    _capture(first_home)
    _sweep(first_home, "run-one", "run-two", by_id=by_id)
    _capture(first_home)
    archive = _backup(first_home)
    if erased:
        done = CliRunner().invoke(app, ["pii", "erase", "subj", "--retention-months", "0"])
        assert done.exit_code == 0, done.output
        _sweep(first_home, "run-one", by_id=by_id)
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


@pytest.mark.parametrize("by_id", [False, True], ids=["by-hmac", "by-id"])
@pytest.mark.parametrize("home_after", ["moved", "lost"])
def test_the_other_capsule_of_a_lost_shred_does_not_bring_its_key_back(
    first_home: Path, monkeypatch: pytest.MonkeyPatch, home_after: str, by_id: bool
) -> None:
    """One key covers every capsule of its subject, so the receipt of its shred lists each."""
    _capture(first_home)
    _sweep(first_home, "run-one", "run-two", by_id=by_id)
    _capture(first_home)
    archive = _backup(first_home)
    _sweep(first_home, "run-one", "run-two", by_id=by_id, log="lost.jsonl")
    _sweep(first_home, "run-two", by_id=by_id)
    assert _reasons(first_home) == [None, "already_shredded", "already_shredded"]
    if home_after == "moved":
        _move(first_home, "second", monkeypatch)
        target = first_home.parent / "restored"
    else:  # the host is lost, and the set is restored at the same path
        shutil.rmtree(first_home)
        target = first_home

    ok, replay = _restore(archive, target)

    assert not ok and not replay.ok, replay.detail
    assert "found no key" in replay.detail
    assert _key(target) is not None


@pytest.mark.parametrize("by_id", [False, True], ids=["by-hmac", "by-id"])
@pytest.mark.parametrize("moves", [("second",), ("second", "third")], ids=["one", "two"])
def test_a_sweep_of_the_other_capsule_after_a_move_does_not_stop_the_replay(
    first_home: Path, monkeypatch: pytest.MonkeyPatch, moves: tuple[str, ...], by_id: bool
) -> None:
    """That sweep names the receipt at its new path; the record that owns it, at the old one."""
    _capture(first_home)
    archive = _backup(first_home)
    _sweep(first_home, "run-one", "run-two", by_id=by_id)
    home = first_home
    for name in moves:
        home = _move(home, name, monkeypatch)
        _sweep(home, "run-two", by_id=by_id)
    assert _reasons(first_home)[-1] == "already_shredded"
    target = home.parent / "restored"

    ok, replay = _restore(archive, target)

    assert ok and replay.ok, replay.detail
    assert _key(target) is None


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


@pytest.mark.parametrize("by_id", [False, True], ids=["by-hmac", "by-id"])
@pytest.mark.parametrize("swept", [("run-two",), ("run-one", "run-two")], ids=["sibling", "both"])
def test_a_sibling_record_is_answered_by_the_receipt_that_lists_its_capsule(
    first_home: Path, swept: tuple[str, ...], by_id: bool
) -> None:
    """The log lacks the shred; its receipt has the first capsule's name and lists both."""
    _capture(first_home)
    archive = _backup(first_home)
    _sweep(first_home, "run-one", "run-two", log="lost.jsonl", by_id=by_id)
    _sweep(first_home, *swept, by_id=by_id)
    assert _reasons(first_home) == ["already_shredded"] * len(swept)
    target = first_home.parent / "restored"

    ok, replay = _restore(archive, target)

    assert ok and replay.ok, replay.detail
    assert _key(target) is None


def test_a_copied_receipt_answers_for_a_sibling_after_a_move(
    first_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What the restore guide says to do when the home was moved."""
    _capture(first_home)
    archive = _backup(first_home)
    _sweep(first_home, "run-one", "run-two", log="lost.jsonl")
    _sweep(first_home, "run-two")
    second = _move(first_home, "second", monkeypatch)
    target = second.parent / "restored"

    ok, replay = _restore(archive, target)
    assert not ok and not replay.ok, replay.detail
    assert _key(target) is not None

    shutil.copytree(
        second / "evidence" / "erasure", target / "evidence" / "erasure", dirs_exist_ok=True
    )
    ok, replay = _restore(archive, target)

    assert ok and replay.ok, replay.detail
    assert _key(target) is None


def test_a_receipt_that_lists_only_the_first_capsule_proves_nothing_for_the_other(
    first_home: Path,
) -> None:
    """As v0.122.0 and earlier wrote it. It is readable, and the restore says what is wrong."""
    _capture(first_home)
    archive = _backup(first_home)
    _lose_the_shred_and_keep_the_sibling(first_home, "subj")
    _edit_receipt(first_home, capsule_ids_affected=["run-one"])
    target = first_home.parent / "restored"

    ok, replay = _restore(archive, target)

    assert not ok and not replay.ok, replay.detail
    assert "does not prove the shred of their capsule" in replay.detail
    assert "no readable erasure receipt" not in replay.detail
    assert _key(target) is not None


def test_a_covering_receipt_must_have_the_name_that_a_sweep_gives(first_home: Path) -> None:
    """The erasure queue names its receipts after the request: no shred record is of one."""
    _capture(first_home)
    archive = _backup(first_home)
    _lose_the_shred_and_keep_the_sibling(first_home, "subj")
    receipts = first_home / "evidence" / "erasure"
    queued = receipts / "request-1.receipt.json"
    (receipts / "run-one.receipt.json").rename(queued)
    entry = AuditLog(first_home.parent / "audit.jsonl").select([AuditEventType.RETENTION_ACTION])
    (first_home.parent / "audit.jsonl").unlink()
    AuditLog(first_home.parent / "audit.jsonl").append(
        event_type=AuditEventType.RETENTION_ACTION, actor="test", resource_id="run-two",
        details={**entry[0]["details"], "erasure_receipt_ref": str(queued)},
    )
    target = first_home.parent / "restored"

    ok, replay = _restore(archive, target)

    assert not ok and not replay.ok, replay.detail
    assert _key(target) is not None


def test_a_key_made_after_the_shred_is_not_destroyed_by_a_sibling_record(
    first_home: Path,
) -> None:
    """The receipt names the old key, so it shows nothing about the one in the set."""
    _capture(first_home)
    _lose_the_shred_and_keep_the_sibling(first_home, "subj")
    _capture(first_home)
    newer = _key(first_home)
    archive = _backup(first_home)
    target = first_home.parent / "restored"

    ok, replay = _restore(archive, target)

    assert not ok and not replay.ok, replay.detail
    assert "the shred of another capsule" in replay.detail
    assert "is in use, so keep it" in replay.detail
    assert _key(target) == newer


def _killed_sweep(home: Path) -> None:
    """A sweep that destroys the key and dies before the log has a record of it."""

    def killed(*_: object, **__: object) -> None:
        raise _Killed

    with pytest.MonkeyPatch.context() as dying:
        dying.setattr(SweepExecutor, "_shredded", killed)
        with pytest.raises(_Killed):
            _sweep(home, "run-one")


def _sweep_without_room_for_the_receipt(home: Path) -> None:
    """A sweep that destroys the key and logs it, but cannot write the receipt."""

    def full(*_: object, **__: object) -> None:
        raise OSError(28, "No space left on device")

    with pytest.MonkeyPatch.context() as broken:
        broken.setattr("novafabric.retention.actions.atomic_write_bytes", full)
        _sweep(home, "run-one")


def _where(first: Path, where: str, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The restore target: the home that ran the sweep, or one after it was moved."""
    if where == "in-place":
        return first
    second = _move(first, "second", monkeypatch)
    if where == "old-path":
        return first
    if where == "moved-home":
        return second
    third = _move(second, "third", monkeypatch)
    return third.parent / "restored"


WHERE = ["in-place", "moved-home", "old-path", "two-moves"]


@pytest.mark.parametrize("where", WHERE)
def test_a_shred_that_is_not_on_record_yet_does_not_bring_its_key_back(
    first_home: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    """Only the key store knows of it, in the note it committed with the deletion."""
    _capture(first_home)
    archive = _backup(first_home)
    _killed_sweep(first_home)
    target = _where(first_home, where, monkeypatch)

    ok, replay = _restore(archive, target)

    assert ok and replay.ok, replay.detail
    assert _key(target) is None
    assert "1 DEK(s) of shred(s) not yet on record destroyed again" in replay.detail


def test_the_next_sweep_records_a_shred_that_the_restore_replayed_from_a_note(
    first_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _capture(first_home)
    archive = _backup(first_home)
    _killed_sweep(first_home)
    ok, replay = _restore(archive, first_home)
    assert ok, replay.detail

    _sweep(first_home)
    second = _move(first_home, "second", monkeypatch)
    target = second.parent / "restored"
    ok, replay = _restore(archive, target)

    assert _reasons(second) == [None]
    assert ok and replay.ok, replay.detail
    assert _key(target) is None


@pytest.mark.parametrize("where", WHERE)
def test_a_receipt_that_was_never_written_is_answered_by_the_key_stores_note(
    first_home: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    _capture(first_home)
    archive = _backup(first_home)
    _sweep_without_room_for_the_receipt(first_home)
    target = _where(first_home, where, monkeypatch)

    ok, replay = _restore(archive, target)

    assert ok and replay.ok, replay.detail
    assert _key(target) is None


def test_a_set_that_carries_the_note_needs_no_receipt(
    first_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _capture(first_home)
    _sweep_without_room_for_the_receipt(first_home)
    archive = _backup(first_home)
    shutil.rmtree(first_home)  # the host is lost

    ok, replay = _restore(archive, first_home.parent / "restored")

    assert ok and replay.ok, replay.detail


def test_a_note_does_not_destroy_a_key_under_a_legal_hold(first_home: Path) -> None:
    from novafabric.retention.holds import place_hold

    _capture(first_home)
    archive = _backup(first_home)
    _killed_sweep(first_home)
    hold = place_hold("default", "litigation", actor="legal")

    ok, replay = _restore(archive, first_home)

    assert not ok and not replay.ok, replay.detail
    assert hold.hold_id in replay.detail
    assert _key(first_home) is not None


def test_a_note_of_another_deployment_destroys_nothing_else(
    first_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A restore drill on a host whose own home shredded a subject of the same name."""
    _capture(first_home)
    archive = _backup(first_home)
    other = first_home.parent / "other"
    other.mkdir()
    _capture(other)
    _killed_sweep(other)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(other))
    target = first_home.parent / "restored"

    ok, replay = _restore(archive, target)

    assert ok and replay.ok, replay.detail
    assert _key(target) == _key(first_home)
    assert _notes(target) == 0


def _notes(home: Path) -> int:
    conn = sqlite3.connect(home / "dek.db")
    try:
        return int(conn.execute("SELECT COUNT(*) FROM unrecorded_erasures").fetchone()[0])
    finally:
        conn.close()


def test_a_note_that_cannot_be_read_fails_the_restore(first_home: Path) -> None:
    _capture(first_home)
    archive = _backup(first_home)
    _killed_sweep(first_home)
    conn = sqlite3.connect(first_home / "dek.db")
    with conn:
        conn.execute("UPDATE unrecorded_erasures SET receipt_json = 'torn'")
    conn.close()

    ok, replay = _restore(archive, first_home)

    assert not ok and not replay.ok, replay.detail
    assert "may exist again" in replay.detail
    assert "unrecorded_erasures" in replay.detail
    assert "nova pii erase" in replay.detail


def _corrupt_the_notes_page(db: Path) -> None:
    conn = sqlite3.connect(db)
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    (size,) = conn.execute("PRAGMA page_size").fetchone()
    (page,) = conn.execute(
        "SELECT rootpage FROM sqlite_master WHERE name = 'unrecorded_erasures'"
    ).fetchone()
    conn.close()
    with db.open("r+b") as fh:
        fh.seek((page - 1) * size)
        fh.write(b"\xff" * size)


@pytest.fixture()
def locked() -> Iterator[list[sqlite3.Connection]]:
    held: list[sqlite3.Connection] = []
    yield held
    for conn in held:
        conn.close()


def _make_unreadable(db: Path, trouble: str, held: list[sqlite3.Connection]) -> None:
    if trouble == "permission":
        if os.geteuid() == 0:
            pytest.skip("needs file permissions")
        db.chmod(0)
    elif trouble == "locked":
        conn = sqlite3.connect(db)
        conn.execute("PRAGMA locking_mode = EXCLUSIVE")
        conn.execute("BEGIN EXCLUSIVE")
        conn.execute("DELETE FROM data_subject_deks WHERE subject_id = 'nobody'")
        held.append(conn)
    elif trouble == "corrupt-notes":
        _corrupt_the_notes_page(db)
    elif trouble == "directory":
        db.unlink()
        db.mkdir()
    else:  # the volume that the link points to is not mounted
        db.rename(db.parent / "on-the-volume.db")
        db.symlink_to(db.parent / "unmounted" / "dek.db")


TROUBLES = ["permission", "locked", "corrupt-notes", "directory", "dangling-link"]


@pytest.mark.parametrize("trouble", TROUBLES)
def test_a_key_store_that_cannot_be_read_fails_the_restore(
    first_home: Path, locked: list[sqlite3.Connection], trouble: str
) -> None:
    """It may be the only proof that a key of the set was destroyed."""
    _capture(first_home)
    archive = _backup(first_home)
    _killed_sweep(first_home)
    db = first_home / "dek.db"
    _make_unreadable(db, trouble, locked)
    target = first_home.parent / "restored"

    ok, replay = _restore(archive, target)

    assert not ok and not replay.ok, replay.detail
    assert f"{db} cannot be read" in replay.detail
    assert "restore again" in replay.detail
    assert "nova pii erase" in replay.detail
    assert "move it aside" in replay.detail


@pytest.mark.parametrize("trouble", ["permission", "corrupt-notes", "dangling-link"])
def test_a_key_store_that_the_restore_moved_aside_and_cannot_read_fails_it(
    first_home: Path, locked: list[sqlite3.Connection], trouble: str
) -> None:
    _capture(first_home)
    archive = _backup(first_home)
    _killed_sweep(first_home)
    _make_unreadable(first_home / "dek.db", trouble, locked)

    for _ in range(2):  # a second run reads the same moved file
        ok, replay = _restore(archive, first_home)

        assert not ok and not replay.ok, replay.detail
        assert "cannot be read" in replay.detail
        assert ".pre-restore-" in replay.detail


def test_a_present_home_behind_a_link_that_does_not_resolve_fails_the_restore(
    first_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _capture(first_home)
    archive = _backup(first_home)
    link = first_home.parent / "linked-home"
    link.symlink_to(first_home.parent / "unmounted")
    monkeypatch.setenv("NOVAFABRIC_HOME", str(link))
    target = first_home.parent / "restored"

    with pytest.raises(RestoreError, match="Nothing was changed") as refused:
        _restore(archive, target)

    assert f"cannot list {link}" in str(refused.value)
    assert not (target / "dek.db").exists()


def test_an_unreadable_key_store_is_only_named_when_nothing_can_come_back(
    first_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = _backup(first_home)  # no key was made yet, so the set holds none
    other = first_home.parent / "other"
    other.mkdir()
    (other / "dek.db").write_bytes(b"not a database" * 100)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(other))

    ok, replay = _restore(archive, first_home.parent / "restored")

    assert ok and replay.ok, replay.detail
    assert f"{other / 'dek.db'} cannot be read" in replay.detail


def test_the_steps_of_the_refusal_end_in_a_restore_that_passes(
    first_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The key store is past recovery: erase by hand, move the file aside, restore again."""
    _capture(first_home)
    archive = _backup(first_home)
    _killed_sweep(first_home)
    db = first_home / "dek.db"
    db.write_bytes(b"not a database" * 100)
    target = first_home.parent / "restored"
    ok, replay = _restore(archive, target)
    assert not ok, replay.detail

    monkeypatch.setenv("NOVAFABRIC_HOME", str(target))
    done = CliRunner().invoke(app, ["pii", "erase", "subj", "--retention-months", "0"])
    assert done.exit_code == 0, done.output
    monkeypatch.setenv("NOVAFABRIC_HOME", str(first_home))
    db.rename(first_home / "dek.db.unrecovered")
    ok, replay = _restore(archive, target)

    assert ok and replay.ok, replay.detail
    assert _key(target) is None


def test_a_note_counts_although_another_receipt_is_at_the_logged_path(first_home: Path) -> None:
    _capture(first_home)
    archive = _backup(first_home)
    _sweep_without_room_for_the_receipt(first_home)
    (entry,) = AuditLog(first_home.parent / "audit.jsonl").select(
        [AuditEventType.RETENTION_ACTION]
    )
    logged = Path(entry["details"]["erasure_receipt_ref"])
    logged.parent.mkdir(parents=True, exist_ok=True)
    body = {"subject_id": "nobody", "erased_at": "2020-01-01T00:00:00+00:00"}
    logged.write_text(json.dumps(body), encoding="utf-8")
    target = first_home.parent / "restored"

    ok, replay = _restore(archive, target)

    assert _key(target) is None, replay.detail
    assert ok and replay.ok, replay.detail


def test_a_note_of_a_logged_record_names_the_hold_once(first_home: Path) -> None:
    from novafabric.retention.holds import place_hold

    _capture(first_home)
    archive = _backup(first_home)
    _sweep_without_room_for_the_receipt(first_home)
    place_hold("default", "litigation", actor="legal")

    ok, replay = _restore(archive, first_home.parent / "restored")

    assert not ok and not replay.ok, replay.detail
    assert "1 resurrected DEK(s) left in place" in replay.detail


def _needs_permissions() -> None:
    if os.geteuid() == 0:
        pytest.skip("needs file permissions")


@pytest.fixture()
def closed() -> Iterator[list[Path]]:
    """Directories and files whose mode a test takes away, given back afterwards."""
    paths: list[Path] = []
    yield paths
    for path in paths:
        with contextlib.suppress(OSError):
            path.chmod(0o700)


def _close(path: Path, mode: int, closed: list[Path]) -> None:
    _needs_permissions()
    path.chmod(mode)
    closed.append(path)


def _cli_restore(archive: Path, target: Path) -> tuple[int, str]:
    result = CliRunner().invoke(
        app,
        ["restore", str(archive), "--home", str(target), "--force"],
        env={"COLUMNS": "10000"},
    )
    return result.exit_code, result.output


def test_a_present_home_that_cannot_be_searched_is_refused_and_says_what_works(
    first_home: Path, monkeypatch: pytest.MonkeyPatch, closed: list[Path]
) -> None:
    _capture(first_home)
    archive = _backup(first_home)
    _killed_sweep(first_home)
    parent = first_home.parent / "parent"
    parent.mkdir()
    present = parent / "home"
    first_home.rename(present)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(present))
    target = parent.parent / "restored"
    _close(parent, 0, closed)

    code, output = _cli_restore(archive, target)
    # The command's console folds at the terminal width, wherever a long path happens to fall.
    unfolded = output.replace("\n", "")

    assert code == 1, output
    assert f"cannot list {present}" in unfolded
    assert "Nothing was changed" in unfolded
    assert "another NOVAFABRIC_HOME" in unfolded
    assert "Set NOVAFABRIC_HOME to a directory you can write to" not in unfolded
    assert not (target / "dek.db").exists()

    parent.chmod(0o700)  # what the refusal says to do
    code, output = _cli_restore(archive, target)

    assert code == 0, output
    assert _key(target) is None


def test_a_present_home_that_cannot_be_listed_is_named(
    first_home: Path, closed: list[Path]
) -> None:
    """A note that only a moved-aside store holds is not passed over."""
    _capture(first_home)
    archive = _backup(first_home)
    _killed_sweep(first_home)
    aside = first_home / ".pre-restore-earlier"
    aside.mkdir()
    for db in first_home.glob("dek.db*"):
        db.rename(aside / db.name)
    target = first_home.parent / "restored"
    _close(first_home, 0o300, closed)

    with pytest.raises(RestoreError, match="Nothing was changed") as refused:
        _restore(archive, target)

    assert f"cannot list {first_home}" in str(refused.value)
    first_home.chmod(0o700)
    ok, replay = _restore(archive, target)
    assert ok, replay.detail
    assert _key(target) is None


@pytest.mark.parametrize("wal", [False, True], ids=["alone", "with-a-wal"])
def test_an_emptied_key_store_is_not_read_as_one_without_notes(
    first_home: Path, wal: bool
) -> None:
    _capture(first_home)
    archive = _backup(first_home)
    _killed_sweep(first_home)
    db = first_home / "dek.db"
    for side in first_home.glob("dek.db-*"):
        side.unlink()
    db.write_bytes(b"")
    if wal:
        (first_home / "dek.db-wal").write_bytes(b"x" * 4096)

    ok, replay = _restore(archive, first_home.parent / "restored")

    assert not ok and not replay.ok, replay.detail
    assert f"{db} cannot be read" in replay.detail
    assert db.stat().st_size == 0  # and nothing opened it, which would drop the -wal
    assert (first_home / "dek.db-wal").exists() is wal


BLOCKED = ["closed-directory", "closed-file", "dangling-link"]


def _block(path: Path, how: str, closed: list[Path]) -> None:
    """Make the file at *path* one that cannot be looked at or read."""
    if how == "closed-directory":
        _close(path.parent, 0, closed)
    elif how == "closed-file":
        _close(path, 0, closed)
    else:
        path.rename(path.with_name("moved-away"))
        path.symlink_to(path.parent / "unmounted" / path.name)


@pytest.mark.parametrize("how", BLOCKED)
def test_a_decision_log_that_cannot_be_read_fails_the_step(
    first_home: Path, monkeypatch: pytest.MonkeyPatch, closed: list[Path], how: str
) -> None:
    _capture(first_home)
    archive = _backup(first_home)
    _sweep(first_home, "run-one")
    logs = first_home.parent / "logs"
    logs.mkdir()
    log = logs / "audit.jsonl"
    shutil.copy(first_home.parent / "audit.jsonl", log)
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(first_home.parent / "own.jsonl"))
    _block(log, how, closed)
    target = first_home.parent / "restored"

    try:
        result = restore_backup(archive, home=target, force=True, decision_log_path=log)
    except RestoreError as exc:  # refused before anything changed
        assert "Nothing was changed" in str(exc)
        return
    replay = next(s for s in result.steps if s.name == "crypto-shred-replay")

    assert not result.ok and not replay.ok, replay.detail
    assert str(log) in replay.detail


@pytest.mark.parametrize("how", BLOCKED)
def test_a_moved_aside_log_that_cannot_be_read_fails_the_restore(
    first_home: Path, closed: list[Path], how: str
) -> None:
    """The log an earlier restore moved aside can be the only record of a shred."""
    _capture(first_home)
    archive = _backup(first_home)
    _sweep(first_home, "run-one")
    target = first_home.parent / "restored"
    aside = target / ".pre-restore-earlier" / "external" / "audit"
    aside.mkdir(parents=True)
    (first_home.parent / "audit.jsonl").rename(aside / "audit.jsonl")
    _block(aside / "audit.jsonl", how, closed)

    try:
        result = restore_backup(archive, home=target, force=True)
    except RestoreError as exc:
        assert "Nothing was changed" in str(exc)
        assert "Keep NOVAFABRIC_HOME" in str(exc)
        return

    assert not result.ok, [s.detail for s in result.steps]
    assert any(str(aside) in s.detail for s in result.steps if not s.ok)


@pytest.mark.parametrize("how", BLOCKED)
def test_an_erasure_queue_that_cannot_be_read_fails_the_restore(
    first_home: Path, monkeypatch: pytest.MonkeyPatch, closed: list[Path], how: str
) -> None:
    _capture(first_home)
    archive = _backup(first_home)
    present = first_home.parent / "present"
    (present / "queue").mkdir(parents=True)
    queue = present / "erasure.db"
    if how == "closed-directory":
        _close(present, 0, closed)
    else:
        queue.write_bytes(b"")
        _block(queue, how, closed)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(present))
    target = first_home.parent / "restored"

    try:
        result = restore_backup(
            archive, home=target, force=True, decision_log_path=first_home.parent / "audit.jsonl"
        )
    except RestoreError as exc:  # a present home that cannot be listed is refused up front
        assert "Nothing was changed" in str(exc)
        return

    assert not result.ok, [s.detail for s in result.steps]


def test_an_error_while_replaying_is_a_failed_step_and_not_a_crash(
    first_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whatever raises it: the files are restored by then, and the operator needs the report."""

    def broken(*_: object, **__: object) -> None:
        raise PermissionError(13, "Permission denied", "/somewhere/else")

    _capture(first_home)
    archive = _backup(first_home)
    _sweep(first_home, "run-one")
    monkeypatch.setattr("novafabric.backup.restore._replay_shred_evidence", broken)

    ok, replay = _restore(archive, first_home.parent / "restored")

    assert not ok and not replay.ok
    assert "/somewhere/else" in replay.detail
    assert "may be back" in replay.detail
    assert "another NOVAFABRIC_HOME" in replay.detail


@pytest.mark.parametrize("room", [True, False], ids=["written", "not-written"])
def test_the_refusal_says_to_name_the_present_home(
    first_home: Path, monkeypatch: pytest.MonkeyPatch, room: bool
) -> None:
    _capture(first_home)
    archive = _backup(first_home)
    if room:
        _sweep(first_home, "run-one")
    else:
        _sweep_without_room_for_the_receipt(first_home)
    first_home.rename(first_home.parent / "elsewhere")
    target = first_home.parent / "restored"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(target))  # nothing says where the home went

    ok, replay = _restore(archive, target)

    assert not ok and not replay.ok, replay.detail
    assert "set NOVAFABRIC_HOME to the home that the deployment uses now" in replay.detail
    assert ("could not write its receipt" in replay.detail) is not room


def _foreign_receipt(first: Path, where: str, target: Path, subject: str) -> None:
    """Put another deployment's receipt of the same capsule names where the replay reads.

    It shredded *subject* over ``run-one`` and ``run-two``. *where* is the path in the log,
    or the ``evidence/erasure/`` of the restored home, with nothing at the logged path.
    """
    other = first.parent / "other"
    other.mkdir()
    _capture(other, subject)
    _sweep(other, "run-one", "run-two", subject=subject, log="other.jsonl")
    name = "run-one.receipt.json"
    logged = first / "evidence" / "erasure" / name
    if where == "restored-home":
        logged.unlink()
        logged = target / "evidence" / "erasure" / name
        logged.parent.mkdir(parents=True)
    shutil.copy(other / "evidence" / "erasure" / name, logged)


FOREIGN = ["logged-path", "restored-home"]


@pytest.mark.parametrize("where", FOREIGN)
def test_a_foreign_sibling_receipt_does_not_pass_the_replay(first_home: Path, where: str) -> None:
    """The log lacks the shred. The receipt names a subject the restored store has no key of."""
    _capture(first_home, "own-subject")
    archive = _backup(first_home)
    _lose_the_shred_and_keep_the_sibling(first_home, "own-subject")
    target = first_home.parent / "restored"
    _foreign_receipt(first_home, where, target, "other-subject")

    ok, replay = _restore(archive, target)

    assert not ok and not replay.ok, replay.detail
    assert _key(target, "own-subject") is not None
    assert "the shred of another capsule" in replay.detail


@pytest.mark.parametrize("where", FOREIGN)
def test_a_foreign_sibling_receipt_does_not_destroy_another_subjects_key(
    first_home: Path, where: str
) -> None:
    _capture(first_home, "own-subject")
    _capture(first_home, "other-subject")
    archive = _backup(first_home)
    _lose_the_shred_and_keep_the_sibling(first_home, "own-subject")
    target = first_home.parent / "restored"
    _foreign_receipt(first_home, where, target, "other-subject")

    ok, replay = _restore(archive, target)

    assert not ok and not replay.ok, replay.detail
    assert _key(target, "other-subject") == _key(first_home, "other-subject")
    assert _key(target, "own-subject") is not None


def test_a_sibling_receipt_that_names_the_key_destroys_it(first_home: Path) -> None:
    _capture(first_home)
    archive = _backup(first_home)
    _lose_the_shred_and_keep_the_sibling(first_home, "subj")
    target = first_home.parent / "restored"

    ok, replay = _restore(archive, target)

    assert ok and replay.ok, replay.detail
    assert _key(target) is None


def test_a_sibling_receipt_cannot_answer_for_a_set_taken_after_the_shred(first_home: Path) -> None:
    """The set holds no key of the subject, so nothing shows that the receipt is this one's."""
    _capture(first_home)
    _lose_the_shred_and_keep_the_sibling(first_home, "subj")
    archive = _backup(first_home)

    ok, replay = _restore(archive, first_home.parent / "restored")

    assert not ok and not replay.ok, replay.detail
    assert "the shred of another capsule" in replay.detail
    assert "set taken after that shred" in replay.detail
    assert "nova pii status" in replay.detail
    assert "Every restore that reads this log fails the same way" in replay.detail


def test_the_log_the_present_home_moved_aside_is_replayed_into_another_home(
    first_home: Path,
) -> None:
    """An older set restored over the present home leaves the shred only in the aside log."""
    _capture(first_home, "other")
    _sweep(first_home, "run-zero", subject="other")  # so that the older set has a log
    older = create_backup(first_home.parent / "older.tar.gz", home=first_home).archive_path
    _capture(first_home)
    later = _backup(first_home)
    _sweep(first_home, "run-one")
    assert restore_backup(older, home=first_home, force=True).ok
    target = first_home.parent / "restored"

    result = restore_backup(later, home=target, force=True)

    assert _key(target) is None, [s.detail for s in result.steps]


@pytest.mark.parametrize("room", [True, False], ids=["written", "not-written"])
@pytest.mark.parametrize("unread", ["dek.db", "erasure.db"])
def test_an_unread_store_and_a_missing_receipt_give_one_instruction_for_the_home(
    first_home: Path, monkeypatch: pytest.MonkeyPatch, unread: str, room: bool
) -> None:
    """Advice to name another home would leave the store that was not read unread for good."""
    _capture(first_home)
    archive = _backup(first_home)
    if room:
        _sweep(first_home, "run-one")
    else:
        _sweep_without_room_for_the_receipt(first_home)
    first_home.rename(first_home.parent / "elsewhere")
    present = first_home.parent / "present"
    present.mkdir()
    (present / unread).write_bytes(b"")
    monkeypatch.setenv("NOVAFABRIC_HOME", str(present))

    result = restore_backup(
        archive,
        home=first_home.parent / "restored",
        force=True,
        decision_log_path=first_home.parent / "audit.jsonl",
    )

    said = " ".join(s.detail for s in result.steps if not s.ok)
    assert not result.ok and "unresolvable" in said, said
    assert str(present / unread) in said
    assert "Keep NOVAFABRIC_HOME" in said
    assert "set NOVAFABRIC_HOME to the home that" not in said
    assert "NOVAFABRIC_HOME must name" not in said


def _queue_step(archive: Path, target: Path) -> tuple[bool, RestoreStepResult]:
    result = restore_backup(
        archive, home=target, force=True, decision_log_path=archive.parent / "audit.jsonl"
    )
    step = next((s for s in result.steps if s.name == "erasure-record-check"), None)
    return result.ok, step or RestoreStepResult(name="none", ok=True, detail="")


@pytest.mark.parametrize("where", ["present-home", "restored-home", "in-the-set"])
def test_the_recovery_for_an_empty_erasure_queue_works(
    first_home: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    """Followed to the letter, from the message: there is no access to fix on an empty file."""
    from novafabric.pii.erasure_queue import ErasureQueue

    _capture(first_home)
    target = first_home.parent / "restored"
    if where == "in-the-set":
        (first_home / "erasure.db").write_bytes(b"")
    else:
        ErasureQueue(first_home / "erasure.db").close()
    archive = _backup(first_home)
    queue = first_home / "erasure.db"
    if where == "restored-home":
        target.mkdir()
        queue = target / "erasure.db"
    if where != "in-the-set":
        queue.write_bytes(b"")
    else:
        queue.unlink()  # the present home has none now: only the set's copy is left
        queue = target / "erasure.db"

    ok, step = _queue_step(archive, target)

    assert not ok and str(queue) in step.detail, step.detail
    assert "Fix the access" not in step.detail
    assert "rename" in step.detail
    assert step.command
    queue.rename(queue.with_name("erasure.db.empty"))
    subprocess.run(shlex.split(step.command), check=True)  # noqa: S603
    ok, step = _queue_step(archive, target)
    assert ok, step.detail


def test_the_printed_recovery_command_can_be_pasted_from_piped_output(
    first_home: Path,
) -> None:
    """Rich folds text at 80 columns when piped; a folded command does not run."""
    _capture(first_home)
    archive = _backup(first_home)
    work = first_home.parent / "a-working-directory-with-a-name-long-enough-to-be-folded"
    (work / "restored").mkdir(parents=True)
    queue = work / "restored" / "erasure.db"
    queue.write_bytes(b"")

    done = subprocess.run(  # noqa: S603
        [
            sys.executable, "-c", "from novafabric.cli.main import app; app()",
            "restore", str(archive), "--home", "restored", "--force",
        ],
        cwd=work,
        env={**os.environ, "COLUMNS": "80"},
        capture_output=True,
        text=True,
    )

    assert done.returncode == 1, done.stdout + done.stderr
    [line] = [line for line in done.stdout.splitlines() if " -c " in line]
    command = shlex.split(line)
    assert command[-1] == str(queue)  # absolute, although --home was not
    queue.rename(queue.with_name("erasure.db.empty"))
    subprocess.run(command, check=True, cwd=first_home.parent)  # noqa: S603
    assert queue.stat().st_size > 0


def _full_disk(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """The disk is full after the first bytes of the member written to a file *name*."""
    from novafabric.backup import restore as module

    real = module._write_member_bytes

    def write(fh: IO[bytes], dst: Path, *, mode: int = 0o644) -> None:
        if dst.name != name or "nova-restore-log-" in str(dst):  # that one is read, not kept
            real(fh, dst, mode=mode)
            return
        sent: list[bytes] = []

        class Short(io.RawIOBase):
            def read(self, size: int = -1) -> bytes:
                if sent:
                    raise OSError(errno.ENOSPC, "No space left on device")
                sent.append(fh.read(10))
                return sent[0]

        real(Short(), dst, mode=mode)

    monkeypatch.setattr(module, "_write_member_bytes", write)


@pytest.mark.parametrize("member", ["registry.db", "dek.db", "audit.jsonl"])
def test_a_full_disk_during_extraction_is_a_report_and_a_retry_works(
    first_home: Path, member: str
) -> None:
    _capture(first_home, "other")
    _sweep(first_home, "run-zero", subject="other")  # so that the set carries the log
    _capture(first_home)
    archive = _backup(first_home)
    _sweep(first_home, "run-one")
    target = first_home.parent / "restored"

    with pytest.MonkeyPatch.context() as full:
        _full_disk(full, member)
        result = restore_backup(archive, home=target, force=True)

    said = " ".join(s.detail for s in result.steps if not s.ok)
    assert not result.ok
    assert "No space left on device" in said and "Do not use" in said, said
    replay = next(s for s in result.steps if s.name == "crypto-shred-replay")
    assert not replay.ok, replay.detail
    assert "does not prove" in replay.detail
    assert not (target / "dek.db").exists() or _key(target) is None
    retried = restore_backup(archive, home=target, force=True)
    assert retried.ok, [s.detail for s in retried.steps if not s.ok]
    assert _key(target) is None


def test_a_stopped_restore_is_printed_and_raises_the_backup_alert(
    first_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _capture(first_home)
    archive = _backup(first_home)
    alerts: list[dict[str, str]] = []
    monkeypatch.setattr(
        "novafabric.events.sources.emit_backup_failed_alert", lambda **kw: alerts.append(kw)
    )
    _full_disk(monkeypatch, "registry.db")

    code, output = _cli_restore(archive, first_home.parent / "restored")

    assert code == 1, output
    assert "Do not use" in output and "Restore FAILED" in output
    [alert] = alerts
    assert alert["operation"] == "restore" and "extract" in alert["reason"]


def test_a_log_moved_into_a_third_home_is_replayed_once_copied_beside_the_target(
    first_home: Path,
) -> None:
    """The documented limit: such a log is not found, and the documented step makes it read."""
    _capture(first_home, "other")
    _sweep(first_home, "run-zero", subject="other")
    older = create_backup(first_home.parent / "older.tar.gz", home=first_home).archive_path
    _capture(first_home)
    later = _backup(first_home)
    _sweep(first_home, "run-one")
    third = first_home.parent / "third"
    assert restore_backup(older, home=third, force=True).ok
    restore_backup(later, home=first_home, force=True)
    assert _key(first_home) is not None  # the limit

    [moved] = third.glob(".pre-restore-*/external/audit/audit.jsonl")
    copy = first_home / ".pre-restore-from-another-home" / "external" / "audit" / "audit.jsonl"
    copy.parent.mkdir(parents=True)
    shutil.copy(moved, copy)
    result = restore_backup(later, home=first_home, force=True)

    assert _key(first_home) is None, [s.detail for s in result.steps]


def test_a_full_disk_while_the_audit_log_is_moved_aside_is_a_report(
    first_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _capture(first_home, "other")
    _sweep(first_home, "run-zero", subject="other")  # so that the set carries the log
    _capture(first_home)
    archive = _backup(first_home)
    _sweep(first_home, "run-one")
    target = first_home.parent / "restored"
    assert restore_backup(archive, home=target, force=True).ok  # something to move aside
    live = first_home.parent / "audit.jsonl"
    before = live.read_bytes()
    logs = set(target.glob(".pre-restore-*/external/audit/audit.jsonl"))
    real = shutil.move

    def move(src: str, dst: str) -> object:
        if Path(src) != live:
            return real(src, dst)
        Path(dst).write_bytes(before[:10])  # the copy to another file system, cut off
        raise OSError(errno.ENOSPC, "No space left on device")

    with pytest.MonkeyPatch.context() as full:
        full.setattr(shutil, "move", move)
        result = restore_backup(archive, home=target, force=True)

    said = " ".join(s.detail for s in result.steps if not s.ok)
    assert not result.ok
    assert "No space left on device" in said and "Do not use" in said, said
    assert result.moved_aside
    assert set(target.glob(".pre-restore-*/external/audit/audit.jsonl")) == logs
    assert live.read_bytes() == before
    retried = restore_backup(archive, home=target, force=True)
    assert retried.ok, [s.detail for s in retried.steps if not s.ok]
    assert _key(target) is None


def test_a_refusal_after_writing_began_still_prints_the_recovery_command(
    first_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.backup import restore as module

    _capture(first_home)
    archive = _backup(first_home)
    target = first_home.parent / "restored-to-a-directory-with-a-name-long-enough-to-fold"
    target.mkdir()
    (target / "erasure.db").write_bytes(b"")
    real = module._extract_members

    def refused(*args: object) -> int:
        real(*args)
        raise RestoreError("Member 'x' is refused")

    monkeypatch.setattr(module, "_extract_members", refused)

    result = CliRunner().invoke(
        app,
        ["restore", str(archive), "--home", str(target), "--force"],
        env={"COLUMNS": "80"},
    )

    assert result.exit_code == 1, result.output
    [line] = [line for line in result.output.splitlines() if " -c " in line]
    assert shlex.split(line)[-1] == str(target / "erasure.db")
