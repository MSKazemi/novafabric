"""A restore re-destroys DEKs that `nova pii erase` and the erasure queue destroyed.

ADR-0181 D4 says shredded stays shredded across a restore, but the replay read
only the retention sweep's ``retention.action`` records. An erasure through
``nova pii erase``, ``POST /api/compliance/pii/erase`` or the erasure queue wrote
an ``erasure.request`` entry the replay never looked at, so restoring a backup
taken before the erasure brought the subject's DEK back.

The fix: a completed erasure records ``dek_fingerprint`` — a domain-separated
SHA-256 of the destroyed key material, never the subject — and the replay
re-destroys any restored DEK row whose key has that fingerprint. Same guards as
the sweep's records: the log's chain must verify and legal holds win.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.audit import AuditEventType, AuditLog
from novafabric.backup import create_backup, restore_backup
from novafabric.cli.main import app
from novafabric.pii.dek import DEKStore
from novafabric.pii.dek.store import ErasureDeferredReceipt, ErasureReceipt, dek_fingerprint

runner = CliRunner()
FINGERPRINT = re.compile(r"^sha256:[0-9a-f]{64}$")


@pytest.fixture(autouse=True)
def _env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("novafabric.backup.create.load_signing_profile", lambda: None)
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    monkeypatch.delenv("NOVA_PII_PEPPER", raising=False)
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A deployment home holding DEKs for two subjects, current for the CLI."""
    from novafabric.registry.store import get_connection, init_schema

    home = tmp_path / "home"
    (home / "capsules").mkdir(parents=True)
    conn = get_connection(home / "registry.db")
    init_schema(conn)
    conn.close()
    store = DEKStore(home / "dek.db")
    store.get_or_create_dek("subj-erased")
    store.get_or_create_dek("subj-kept")
    store.close()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    return home


def _subjects(home: Path) -> set[str]:
    conn = sqlite3.connect(home / "dek.db")
    try:
        return {r[0] for r in conn.execute("SELECT subject_id FROM data_subject_deks")}
    finally:
        conn.close()


def _dek_hex(home: Path, subject: str) -> str:
    conn = sqlite3.connect(home / "dek.db")
    try:
        return str(
            conn.execute(
                "SELECT dek_hex FROM data_subject_deks WHERE subject_id = ?", (subject,)
            ).fetchone()[0]
        )
    finally:
        conn.close()


def _erase_with_cli(subject: str) -> None:
    res = runner.invoke(app, ["pii", "erase", subject, "--retention-months", "0"])
    assert res.exit_code == 0, res.output


def _erasure_events(log: Path) -> list[dict]:
    lines = [json.loads(x) for x in log.read_text().splitlines() if x.strip()]
    return [e for e in lines if e["event_type"] == "erasure.request"]


def _replay_step(result: object) -> object:
    return next(s for s in result.steps if s.name == "crypto-shred-replay")  # type: ignore[attr-defined]


def _append_erasure(log: Path, details: dict) -> None:
    AuditLog(log).append(
        event_type=AuditEventType.ERASURE_REQUEST,
        actor="cli-user",
        resource_id="erasure-receipt:sha256:000000000000",
        details={"via": "nova pii erase", "subject_ref": None, **details},
    )


# ---------------------------------------------------------------------------
# The fingerprint
# ---------------------------------------------------------------------------


def test_fingerprint_is_domain_separated_and_stable() -> None:
    key = "ab" * 32
    fp = dek_fingerprint(key)
    assert FINGERPRINT.match(fp)
    assert fp == dek_fingerprint(key)
    assert fp != dek_fingerprint("cd" * 32)
    assert fp != "sha256:" + hashlib.sha256(key.encode()).hexdigest()  # not a bare hash


def test_a_completed_erasure_receipt_carries_the_destroyed_keys_fingerprint(
    home: Path,
) -> None:
    before = _dek_hex(home, "subj-erased")
    store = DEKStore(home / "dek.db")
    try:
        receipt = store.erase_subject("subj-erased", [], retention_months=0)
    finally:
        store.close()
    assert isinstance(receipt, ErasureReceipt)
    assert receipt.dek_fingerprint == dek_fingerprint(before)


def test_a_deferred_erasure_records_no_fingerprint(home: Path) -> None:
    store = DEKStore(home / "dek.db")
    try:
        receipt = store.erase_subject("subj-erased", [], retention_months=6)
    finally:
        store.close()
    assert isinstance(receipt, ErasureDeferredReceipt)
    assert "dek_fingerprint" not in receipt.model_dump()
    assert "subj-erased" in _subjects(home)


def test_the_cli_audit_entry_carries_the_fingerprint_and_never_the_subject(
    home: Path, tmp_path: Path
) -> None:
    before = _dek_hex(home, "subj-erased")
    _erase_with_cli("subj-erased")
    log = tmp_path / "audit.jsonl"
    [event] = _erasure_events(log)
    assert event["details"]["state"] == "COMPLETED"
    assert event["details"]["dek_fingerprint"] == dek_fingerprint(before)
    text = log.read_text()
    assert "subj-erased" not in text
    assert before not in text  # the key itself never reaches the log


# ---------------------------------------------------------------------------
# Restore replays it
# ---------------------------------------------------------------------------


def test_restoring_a_pre_erasure_backup_does_not_bring_the_dek_back(
    home: Path, tmp_path: Path
) -> None:
    """The bug: back up, erase with `nova pii erase`, restore -> the DEK was back."""
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    _erase_with_cli("subj-erased")
    assert _subjects(home) == {"subj-kept"}

    target = tmp_path / "restored"
    result = restore_backup(archive, home=target, decision_log_path=tmp_path / "audit.jsonl")

    step = _replay_step(result)
    assert step.ok is True, step.detail  # type: ignore[attr-defined]
    assert "1 erased DEK(s) re-destroyed by fingerprint" in step.detail  # type: ignore[attr-defined]
    assert _subjects(target) == {"subj-kept"}  # surgical: the other subject survives
    assert result.ok is True


def test_an_erasure_through_the_queue_records_the_fingerprint(home: Path) -> None:
    from novafabric.pii import erasure_queue as eq

    before = _dek_hex(home, "subj-erased")
    queue = eq.ErasureQueue(home / "erasure.db")
    try:
        record = queue.create_request(
            subject_id="subj-erased", capsule_ids=[], reason="test", requested_by="t"
        )
        final = eq.execute_request(queue, record, home=home, retention_months=0)
    finally:
        queue.close()
    assert final.state == eq.STATE_COMPLETED
    assert (final.receipt or {}).get("dek_fingerprint") == dek_fingerprint(before)


def test_an_entry_without_a_fingerprint_destroys_nothing_in_the_replay_step(
    home: Path, tmp_path: Path
) -> None:
    """Erasures logged before fingerprints existed cannot be matched to a key. The
    replay step counts them; ``erasure-record-check`` decides whether one may have
    come back (tests/backup/test_erasure_record_check_on_restore.py)."""
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    log = tmp_path / "audit.jsonl"
    _append_erasure(log, {"state": "COMPLETED", "receipt_sha256": "0" * 64})

    result = restore_backup(archive, home=tmp_path / "restored", decision_log_path=log)

    step = _replay_step(result)
    assert step.ok is True  # type: ignore[attr-defined]
    assert "1 completed erasure(s) carry no key fingerprint" in step.detail  # type: ignore[attr-defined]
    assert _subjects(tmp_path / "restored") == {"subj-erased", "subj-kept"}


@pytest.mark.parametrize("state", ["DEFERRED", "HELD", "FAILED"])
def test_only_completed_erasures_destroy_keys(
    home: Path, tmp_path: Path, state: str
) -> None:
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    log = tmp_path / "audit.jsonl"
    _append_erasure(
        log, {"state": state, "dek_fingerprint": dek_fingerprint(_dek_hex(home, "subj-erased"))}
    )

    result = restore_backup(archive, home=tmp_path / "restored", decision_log_path=log)

    assert _replay_step(result).ok is True  # type: ignore[attr-defined]
    assert _subjects(tmp_path / "restored") == {"subj-erased", "subj-kept"}


def test_a_malformed_fingerprint_matches_nothing(home: Path, tmp_path: Path) -> None:
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    log = tmp_path / "audit.jsonl"
    raw = _dek_hex(home, "subj-erased")
    _append_erasure(log, {"state": "COMPLETED", "dek_fingerprint": raw})  # the key, not a fingerprint

    result = restore_backup(archive, home=tmp_path / "restored", decision_log_path=log)

    step = _replay_step(result)
    assert "carry no key fingerprint" in step.detail  # type: ignore[attr-defined]
    assert _subjects(tmp_path / "restored") == {"subj-erased", "subj-kept"}


def test_a_fingerprint_from_a_log_whose_chain_breaks_destroys_nothing(
    home: Path, tmp_path: Path
) -> None:
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    log = tmp_path / "audit.jsonl"
    _append_erasure(log, {"state": "COMPLETED", "receipt_sha256": "0" * 64})
    with log.open("a", encoding="utf-8") as fh:  # appended outside the chain
        fh.write(json.dumps({
            "event_type": "erasure.request",
            "details": {
                "state": "COMPLETED",
                "dek_fingerprint": dek_fingerprint(_dek_hex(home, "subj-kept")),
            },
        }) + "\n")

    result = restore_backup(archive, home=tmp_path / "restored", decision_log_path=log)

    step = _replay_step(result)
    assert step.ok is False and "chain" in step.detail  # type: ignore[attr-defined]
    assert _subjects(tmp_path / "restored") == {"subj-erased", "subj-kept"}


def test_a_legal_hold_keeps_a_fingerprint_matched_dek_and_fails_the_step(
    home: Path, tmp_path: Path
) -> None:
    from novafabric.retention.holds import place_hold

    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    _erase_with_cli("subj-erased")
    hold = place_hold("default", "litigation", actor="legal")

    result = restore_backup(
        archive, home=tmp_path / "restored", decision_log_path=tmp_path / "audit.jsonl"
    )

    step = _replay_step(result)
    assert step.ok is False  # type: ignore[attr-defined]
    assert hold.hold_id in step.detail  # type: ignore[attr-defined]
    assert "subj-erased" in _subjects(tmp_path / "restored")
    assert result.ok is False


def test_an_in_place_force_restore_replays_from_the_moved_aside_live_log(
    home: Path, tmp_path: Path
) -> None:
    """The common case: the set carries the (older) audit log, the erasure lives only
    in the live log that `--force` moves aside, and no decision log is named."""
    log = tmp_path / "audit.jsonl"
    AuditLog(log).append(
        event_type=AuditEventType.ERASURE_REQUEST, actor="x", resource_id="r",
        details={"state": "DEFERRED"},
    )
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    _erase_with_cli("subj-erased")

    result = restore_backup(archive, home=home, force=True)

    step = _replay_step(result)
    assert step.ok is True, step.detail  # type: ignore[attr-defined]
    assert _subjects(home) == {"subj-kept"}


def _erase_then_restore_in_place(home: Path, tmp_path: Path) -> Path:
    """A set taken before an erasure, restored in place once: the live log, the only
    record of the erasure, is now under the home's first ``.pre-restore-…/``."""
    AuditLog(tmp_path / "audit.jsonl").append(
        event_type=AuditEventType.ERASURE_REQUEST, actor="x", resource_id="r",
        details={"state": "DEFERRED"},
    )
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    _erase_with_cli("subj-erased")
    assert restore_backup(archive, home=home, force=True).ok
    assert _subjects(home) == {"subj-kept"}
    # Aside directories are named to the second.
    time.sleep(1.1)
    return archive


def test_a_second_force_restore_does_not_bring_the_dek_back(
    home: Path, tmp_path: Path
) -> None:
    archive = _erase_then_restore_in_place(home, tmp_path)

    result = restore_backup(archive, home=home, force=True)

    step = _replay_step(result)
    assert step.ok is True, step.detail  # type: ignore[attr-defined]
    assert _subjects(home) == {"subj-kept"}


def test_a_broken_log_from_an_earlier_restore_fails_the_step(
    home: Path, tmp_path: Path
) -> None:
    archive = _erase_then_restore_in_place(home, tmp_path)
    [aside] = home.glob(".pre-restore-*/external/audit/audit.jsonl")
    with aside.open("a", encoding="utf-8") as fh:
        fh.write("not an audit line\n")

    result = restore_backup(archive, home=home, force=True)

    step = _replay_step(result)
    assert step.ok is False  # type: ignore[attr-defined]
    assert str(aside) in step.detail  # type: ignore[attr-defined]
    assert result.ok is False


def test_an_unreadable_dek_store_fails_the_step_without_raising(
    home: Path, tmp_path: Path
) -> None:
    from novafabric.backup.restore import _replay_crypto_shreds

    log = tmp_path / "audit.jsonl"
    _append_erasure(log, {"state": "COMPLETED", "dek_fingerprint": dek_fingerprint("ab" * 32)})
    target = tmp_path / "broken"
    (target / "dek.db").mkdir(parents=True)  # a directory where the store should be

    step = _replay_crypto_shreds(target, [log])

    assert step.ok is False
    assert "cannot be read" in step.detail


def test_a_key_that_cannot_be_destroyed_fails_the_step_without_raising(
    home: Path, tmp_path: Path
) -> None:
    from novafabric.backup.restore import _replay_crypto_shreds

    log = tmp_path / "audit.jsonl"
    key = _dek_hex(home, "subj-erased")
    _append_erasure(log, {"state": "COMPLETED", "dek_fingerprint": dek_fingerprint(key)})
    (home / "dek.db").chmod(0o444)
    try:
        step = _replay_crypto_shreds(home, [log])
    finally:
        (home / "dek.db").chmod(0o644)

    assert step.ok is False
    assert "could not be checked or destroyed" in step.detail
    assert "subj-erased" in _subjects(home)
