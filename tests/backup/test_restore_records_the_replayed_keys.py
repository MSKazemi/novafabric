"""A restore says in the audit log which keys its replay destroyed, and which it kept.

It gave numbers in its output only. After the restore nothing on record told a key that
was destroyed again from one that was kept because it is newer, held or cannot be told.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from novafabric.audit import AuditEventType, AuditLog
from novafabric.backup import create_backup, restore_backup
from novafabric.backup.models import RestoreResult
from novafabric.backup.restore import _force_shred_dek
from novafabric.object_capsule_store.backend_router import InMemoryWormAdapter
from novafabric.object_capsule_store.cas import compute_sha256
from novafabric.object_capsule_store.manifest_chain import ManifestChainWriter
from novafabric.pii import erasure_queue as eq
from novafabric.pii.dek import DEKStore
from novafabric.pii.dek.store import dek_fingerprint
from novafabric.pii.erasure_audit import audit_erasure
from novafabric.registry.store import get_connection, init_schema
from novafabric.retention.actions import SweepExecutor
from novafabric.retention.holds import place_hold
from novafabric.retention.models import RetentionBinding, SweepItem
from novafabric.retention.sweep import HoldContext, plan_sweep

STEP = "key-replay-record"
SHRED = RetentionBinding.model_validate(
    {"id": "all", "match": {"age": "PT0S"}, "window": "PT0S", "action": "crypto-shred"}
)


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr("novafabric.backup.create.load_signing_profile", lambda: None)
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    home = tmp_path / "home"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    (home / "capsules").mkdir(parents=True)
    conn = get_connection(home / "registry.db")
    init_schema(conn)
    conn.close()
    return home


def _capture(home: Path, subject: str) -> str:
    """What a capture does to the key store; the fingerprint of the key it uses."""
    store = DEKStore(home / "dek.db")
    try:
        return dek_fingerprint(store.get_or_create_dek(subject).dek_hex)
    finally:
        store.close()


def _shred(home: Path, subject: str, run: str) -> None:
    from datetime import datetime, timedelta, timezone

    created = datetime.now(timezone.utc) - timedelta(days=1)
    item = SweepItem(item_id=run, created_at=created, pii_subject_id=subject)
    store = DEKStore(home / "dek.db")
    try:
        SweepExecutor(
            registry="reg", principal="test", audit_log=AuditLog(home.parent / "audit.jsonl"),
            dek_store=store, receipt_dir=home / "evidence" / "erasure", retention_months=0,
            hold_check=lambda _: None,
        ).execute(plan_sweep([item], [SHRED], HoldContext()), dry_run=False)
    finally:
        store.close()


def _erase(home: Path, subject: str) -> None:
    store = DEKStore(home / "dek.db")
    try:
        receipt = store.erase_subject(subject, [], retention_months=0)
    finally:
        store.close()
    audit_erasure(subject, receipt, actor="test", via="test")


def _erase_through_the_queue(home: Path, subject: str, *, logged: bool) -> str:
    """An erasure of the dashboard, with the entry older releases wrote: no fingerprint."""
    queue = eq.ErasureQueue(home / "erasure.db")
    try:
        request = queue.create_request(subject_id=subject, capsule_ids=[])
        done = eq.execute_request(queue, request, home=home, retention_months=0)
    finally:
        queue.close()
    if logged:
        AuditLog(home.parent / "audit.jsonl").append(
            event_type=AuditEventType.ERASURE_REQUEST, actor="test", resource_id="request",
            details={"state": "COMPLETED", "receipt_sha256": done.receipt_sha256},
        )
    return done.request_id


def _backup(home: Path) -> Path:
    return create_backup(home.parent / "set.tar.gz", home=home).archive_path


def _restore(archive: Path, home: Path) -> RestoreResult:
    return restore_backup(archive, home=home, force=True)


def _entries(home: Path) -> list[dict[str, Any]]:
    log = home.parent / "audit.jsonl"
    assert AuditLog(log).verify() == []
    found = [json.loads(line) for line in log.read_text().splitlines()]
    return [e for e in found if e["event_type"] == "restore.key_replay"]


def _said(home: Path) -> dict[str, tuple[str, str | None]]:
    """``{fingerprint: (outcome, reason)}``; one entry for a key."""
    details = [e["details"] for e in _entries(home)]
    said = {d["dek_fingerprint"]: (d["outcome"], d.get("reason")) for d in details}
    assert len(said) == len(details), details
    return said


def _step(result: RestoreResult) -> Any:
    return next((s for s in result.steps if s.name == STEP), None)


def test_a_destroyed_key_and_a_newer_one_are_both_on_record(home: Path) -> None:
    old = _capture(home, "subj-a")
    _shred(home, "subj-b", "run-0")  # no key: nothing to say about it later
    _capture(home, "subj-b")
    _shred(home, "subj-b", "run-b")
    new = _capture(home, "subj-b")
    other = _capture(home, "subj-c")
    archive = _backup(home)
    _shred(home, "subj-a", "run-a")

    result = _restore(archive, home)

    assert result.ok, [s for s in result.steps if not s.ok]
    assert _said(home) == {old: ("destroyed", None), new: ("kept", "newer_key")}
    assert other not in json.dumps(_entries(home))
    [destroyed] = [e for e in _entries(home) if e["details"]["outcome"] == "destroyed"]
    assert (destroyed["actor"], destroyed["resource_id"]) == ("nova restore", "run-a")
    assert destroyed["details"]["home"] == str(home)
    assert destroyed["details"]["record_id"]
    assert "subj-" not in json.dumps(_entries(home))
    assert "1 key(s) destroyed again and 1 kept" in _step(result).detail


def test_a_manifest_only_restore_records_its_replay_too(home: Path) -> None:
    """Its set holds no ``dek.db``; the replay runs on the one already in the home."""
    bucket = InMemoryWormAdapter()
    sha = compute_sha256(b"capsule")
    uri = f"capsules/tenant/{sha[:4]}/{sha}/data.zst"
    bucket.put_object(uri, b"capsule", sha256_hex=sha, retention_days=1)
    ManifestChainWriter(bucket).append("tenant", "run-1", capsule_uri=uri, capsule_sha256=sha)
    old = _capture(home, "subj-a")
    _capture(home, "subj-b")
    _shred(home, "subj-b", "run-b")
    new = _capture(home, "subj-b")
    archive = create_backup(
        home.parent / "set.tar.gz", home=home, profile="manifest", adapter=bucket
    ).archive_path
    shutil.copy(home / "dek.db", home.parent / "dek.before")
    _shred(home, "subj-a", "run-a")
    shutil.copy(home.parent / "dek.before", home / "dek.db")  # the key is back

    result = restore_backup(archive, home=home, force=True, adapter=bucket)

    assert result.ok, [s for s in result.steps if not s.ok]
    assert _said(home) == {old: ("destroyed", None), new: ("kept", "newer_key")}
    assert "1 key(s) destroyed again and 1 kept" in _step(result).detail
    assert "subj-" not in json.dumps(_entries(home))


def test_nothing_is_recorded_when_no_named_key_is_there(home: Path) -> None:
    _capture(home, "subj-a")
    _shred(home, "subj-a", "run-a")
    _capture(home, "subj-c")

    result = _restore(_backup(home), home)

    assert result.ok, [s for s in result.steps if not s.ok]
    assert _entries(home) == [] and _step(result) is None


def test_a_key_that_an_erasure_destroyed_is_on_record(home: Path) -> None:
    key = _capture(home, "subj-a")
    archive = _backup(home)
    _erase(home, "subj-a")

    assert _restore(archive, home).ok
    assert _said(home) == {key: ("destroyed", None)}


@pytest.mark.parametrize("logged", [True, False])
def test_a_key_that_the_queue_names_is_on_record(home: Path, logged: bool) -> None:
    key = _capture(home, "subj-a")
    archive = _backup(home)
    request = _erase_through_the_queue(home, "subj-a", logged=logged)

    assert _restore(archive, home).ok is logged
    assert _said(home) == {key: ("destroyed", None) if logged else ("kept", "not_proven")}
    [entry] = _entries(home)
    assert entry["resource_id"] == entry["details"]["request_id"] == request


@pytest.mark.parametrize("by", ["sweep", "erasure", "queue"])
def test_a_key_that_a_hold_keeps_is_on_record(home: Path, by: str) -> None:
    key = _capture(home, "subj-a")
    archive = _backup(home)
    if by == "sweep":
        _shred(home, "subj-a", "run-a")
    elif by == "erasure":
        _erase(home, "subj-a")
    else:
        _erase_through_the_queue(home, "subj-a", logged=True)
    hold = place_hold("default", "litigation", actor="legal")

    assert _restore(archive, home).ok is False
    assert _said(home) == {key: ("kept", "legal_hold_active")}
    assert _entries(home)[0]["details"]["hold_ids"] == [hold.hold_id]


def test_a_key_that_cannot_be_told_is_on_record(home: Path) -> None:
    _capture(home, "subj-a")
    _shred(home, "subj-a", "run-a")
    receipt = home / "evidence" / "erasure" / "run-a.receipt.json"
    data = json.loads(receipt.read_text())
    receipt.write_text(json.dumps({k: v for k, v in data.items() if k != "erased_at"}))
    new = _capture(home, "subj-a")

    assert _restore(_backup(home), home).ok is False
    assert _said(home) == {new: ("kept", "cannot_be_told")}


def test_a_key_that_two_records_judge_has_one_entry_with_the_last_word(home: Path) -> None:
    """Newer than the first shred, and destroyed by the second."""
    _capture(home, "subj-a")
    _shred(home, "subj-a", "run-1")
    second = _capture(home, "subj-a")
    archive = _backup(home)
    _shred(home, "subj-a", "run-2")

    assert _restore(archive, home).ok
    assert _said(home) == {second: ("destroyed", None)}
    assert _entries(home)[0]["resource_id"] == "run-2"


def test_a_key_that_could_not_be_destroyed_is_on_record(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = _capture(home, "subj-a")
    archive = _backup(home)
    _shred(home, "subj-a", "run-a")

    def refuse(*_: object) -> None:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr("novafabric.backup.restore._force_shred_dek", refuse)
    assert _restore(archive, home).ok is False
    assert _said(home) == {key: ("failed", None)}


def test_a_log_that_does_not_take_the_entry_fails_the_restore(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = _capture(home, "subj-a")
    archive = _backup(home)
    _shred(home, "subj-a", "run-a")

    def refuse(*_: object, **__: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(AuditLog, "append", refuse)
    result = _restore(archive, home)

    assert result.ok is False
    step = _step(result)
    assert step.ok is False
    # The only record of it is now this line.
    assert f"destroyed {key}" in step.detail and "No space left" in step.detail
    assert "subj-" not in step.detail


@pytest.mark.parametrize("open_beside", [False, True])
def test_the_replay_leaves_no_text_of_the_key(home: Path, open_beside: bool) -> None:
    """The overwrite was in the WAL only while another program had the store open."""
    store = DEKStore(home / "dek.db")
    hexes = [store.get_or_create_dek(f"subj-{n}").dek_hex for n in range(20)]
    other = store if open_beside else None
    if other is None:
        store.close()

    _force_shred_dek(home / "dek.db", "subj-7")

    left = b"".join(p.read_bytes() for p in home.glob("dek.db*"))
    assert hexes[7].encode() not in left
    assert all(h.encode() in left for n, h in enumerate(hexes) if n != 7)
    if other is not None:
        other.close()


@pytest.mark.parametrize("by_queue", [False, True])
def test_a_key_whose_text_may_stay_in_the_file_is_on_record_as_such(
    home: Path, monkeypatch: pytest.MonkeyPatch, by_queue: bool
) -> None:
    """Another program began to read the store after it was cleared of older copies."""
    from novafabric.pii.dek import store as store_module

    key = _capture(home, "subj-a")
    archive = _backup(home)
    if by_queue:
        _erase_through_the_queue(home, "subj-a", logged=True)
    else:
        _shred(home, "subj-a", "run-a")
    readers: list[sqlite3.Connection] = []
    clear = store_module.drop_old_key_copies

    def clear_then_read(conn: sqlite3.Connection) -> None:
        clear(conn)
        conn.execute("PRAGMA busy_timeout=50")
        path = conn.execute("PRAGMA database_list").fetchone()[2]
        reader = sqlite3.connect(path)
        reader.execute("BEGIN")
        reader.execute("SELECT count(*) FROM data_subject_deks").fetchone()
        readers.append(reader)

    monkeypatch.setattr(store_module, "drop_old_key_copies", clear_then_read)
    result = _restore(archive, home)
    for reader in readers:
        reader.close()

    assert len(readers) == 1
    [entry] = _entries(home)
    assert entry["details"]["outcome"] == "destroyed"
    assert entry["details"]["dek_fingerprint"] == key
    assert entry["details"]["key_text_may_remain"] is True
    step = _step(result)
    assert step.ok and "The text of 1 destroyed key(s) may still be in dek.db" in step.detail


def test_a_key_that_is_gone_from_the_file_has_no_such_note(home: Path) -> None:
    _capture(home, "subj-a")
    archive = _backup(home)
    _shred(home, "subj-a", "run-a")
    result = _restore(archive, home)
    [entry] = _entries(home)
    assert entry["details"]["outcome"] == "destroyed"
    assert "key_text_may_remain" not in entry["details"]
    assert "may still be in" not in _step(result).detail


@pytest.mark.parametrize("first", ["subj-held", "subj-free"])
@pytest.mark.parametrize("by", ["sweep", "queue"])
def test_the_refusal_names_the_hold_in_either_order(home: Path, by: str, first: str) -> None:
    """A binding's hold covers one subject's capsule; the record judged after it is not held."""
    for subject, run, tag in (("subj-held", "run-held", "trade"), ("subj-free", "run-free", "x")):
        _capture(home, subject)
        capsule = home / "capsules" / run
        capsule.mkdir()
        (capsule / "capsule.yaml").write_text(
            f"run_id: {run}\ncreated_at: '2020-01-01T00:00:00+00:00'\n"
            f"metadata:\n  tags: {tag}\n  pii_subject_id: {subject}\n"
        )
    archive = _backup(home)
    erasures = [("subj-held", "run-held"), ("subj-free", "run-free")]
    for subject, run in sorted(erasures, key=lambda e: e[0] != first):
        if by == "sweep":
            _shred(home, subject, run)
        else:
            _erase_through_the_queue(home, subject, logged=True)
    policy = home / "registries" / "keeper" / "retention-policy.yaml"
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text(
        "version: 1\nregistry: keeper\nretention_days: 0\nbindings:\n"
        "  - id: keep-trade\n    match:\n      tag: trade\n    window: P3650D\n"
        "    action: purge\n    legal_hold: true\n"
    )

    result = restore_backup(
        archive, home=home.parent / "restored", force=True,
        decision_log_path=home.parent / "audit.jsonl",
    )

    name = "crypto-shred-replay" if by == "sweep" else "erasure-record-check"
    step = next(s for s in result.steps if s.name == name)
    assert step.ok is False
    assert "legal hold(s) binding:keeper/keep-trade active" in step.detail, step.detail
