"""ADR-0159 D5 / NF-277 — retention-posture renderer and its read-only collectors.

Acceptance criteria covered:
- the RFC 3161 timestamp is reported **when the bundle carries one** (``complete``) and
  ``missing``-with-reason only when it genuinely was not obtained (never "always missing");
- a TSR whose digest does not match the manifest, or that the TSA did not grant, is ``partial``;
- WORM: cloud receipt -> complete; local dev adapter -> partial (not true WORM); expired lock or
  failed integrity -> partial; none -> missing;
- retention-policy / legal-hold posture read from the registry; absent registry -> missing;
- audit trail: entries -> complete; broken hash chain / unparseable line -> partial; none -> missing;
- corrupt sealed evidence raises ``CorruptEvidenceError``; no compliant/verdict field anywhere.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import tracemalloc
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from seal._tsa_pki import TokenSpec, make_tsa_cert, make_tsr
from seal._x509_pki import make_cert

from novafabric.audit import AuditEventType, AuditLog
from novafabric.compliance.export.finance import retention_collect as rc
from novafabric.compliance.export.finance.retention import (
    LOCAL_WORM_REASON,
    REGIME_TEXT,
    AuditFacts,
    BundleFacts,
    Regime,
    TimestampFacts,
    WormFacts,
    audit_row,
    build_retention_attestation,
    hold_row,
    policy_row,
    timestamp_row,
    worm_row,
)
from novafabric.compliance.export.provenance import EvidenceSource
from novafabric.storage._local_worm import LocalWormAdapter

NOW = datetime(2026, 9, 1, tzinfo=UTC)
TSR_GRANTED = bytes([0x30, 0x05, 0x30, 0x03, 0x02, 0x01, 0x00])
TSR_REJECTED = bytes([0x30, 0x05, 0x30, 0x03, 0x02, 0x01, 0x02])
TSR_GARBAGE = bytes([0x04, 0x00])
ENVELOPE = b'{"payload":"x"}'
_TSA = make_tsa_cert(make_cert("test-root", issuer=None, ca=True))


def _tsr_over(data: bytes) -> bytes:
    """A really signed token whose imprint is SHA-256 of ``data``."""
    return make_tsr(_TSA, TokenSpec(digest=hashlib.sha256(data).digest()))


TSR_VALID = _tsr_over(ENVELOPE)


def _bundle(
    tmp_path: Path,
    name: str = "b.zip",
    *,
    run_id: str = "run-1",
    tsr: bytes | None = None,
    manifest_extra: dict[str, object] | None = None,
) -> Path:
    manifest: dict[str, object] = {"bundle_id": "BND1", "subject": {"run_id": run_id}}
    if tsr is not None:
        manifest.update(
            timestamp_status="ok",
            timestamp_tsa_url="https://tsa.example",
            manifest_dsse_tsr_sha256="sha256:" + hashlib.sha256(tsr).hexdigest(),
        )
    manifest.update(manifest_extra or {})
    path = tmp_path / name
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("manifest.json", json.dumps(manifest))
        zf.writestr("attestations/run.intoto.json", ENVELOPE)
        if tsr is not None:
            zf.writestr("manifest.dsse.tsr", tsr)
    return path


# ---------------------------------------------------------------------------
# Trusted timestamp — reported when present, missing only when genuinely absent
# ---------------------------------------------------------------------------


def test_timestamp_present_is_complete(tmp_path: Path) -> None:
    _, run_id, ts = rc.read_bundle(_bundle(tmp_path, tsr=TSR_VALID))
    row = timestamp_row("b.zip", ts)
    assert run_id == "run-1"
    assert row.status == "complete" and row.reason is None
    assert row.facts["tsa_url"] == "https://tsa.example"
    assert row.facts["pki_status"] == "0"
    assert "messageImprint" in row.facts["verification"]
    assert row.source_refs == ["b.zip!manifest.dsse.tsr"]


def test_timestamp_absent_is_missing_with_reason(tmp_path: Path) -> None:
    _, _, ts = rc.read_bundle(_bundle(tmp_path))
    row = timestamp_row("b.zip", ts)
    assert row.status == "missing" and "--timestamp not requested" in (row.reason or "")
    assert row.source_refs == [] and row.evidence_source is EvidenceSource.unverifiable


def test_timestamp_failed_request_reason(tmp_path: Path) -> None:
    extra = {"timestamp_status": "failed", "timestamp_failure_reason": "TSA unreachable"}
    _, _, ts = rc.read_bundle(_bundle(tmp_path, manifest_extra=extra))
    row = timestamp_row("b.zip", ts)
    assert row.status == "missing" and "TSA unreachable" in (row.reason or "")


def test_timestamp_status_ok_without_tsr(tmp_path: Path) -> None:
    _, _, ts = rc.read_bundle(_bundle(tmp_path, manifest_extra={"timestamp_status": "ok"}))
    assert "manifest.dsse.tsr is absent" in (timestamp_row("b", ts).reason or "")


@pytest.mark.parametrize(
    ("tsr", "extra", "needle"),
    [
        (TSR_GRANTED, {"manifest_dsse_tsr_sha256": "0" * 64}, "digest does not match"),
        (TSR_REJECTED, None, "PKIStatus=2"),
        (TSR_GARBAGE, None, "could not be parsed"),
    ],
)
def test_timestamp_defects_are_partial(
    tmp_path: Path, tsr: bytes, extra: dict[str, object] | None, needle: str
) -> None:
    _, _, ts = rc.read_bundle(_bundle(tmp_path, tsr=tsr, manifest_extra=extra))
    row = timestamp_row("b.zip", ts)
    assert row.status == "partial" and needle in (row.reason or "")


def test_timestamp_over_other_data_is_partial(tmp_path: Path) -> None:
    """The manifest naming the token's digest says nothing about what the token timestamps."""
    other = _tsr_over(b"some other data")
    row = timestamp_row("b.zip", rc.read_bundle(_bundle(tmp_path, tsr=other))[2])
    assert row.status == "partial" and "messageImprint" in (row.reason or "")
    assert "verification" not in row.facts


def test_timestamp_without_a_token_is_partial(tmp_path: Path) -> None:
    row = timestamp_row("b.zip", rc.read_bundle(_bundle(tmp_path, tsr=TSR_GRANTED))[2])
    assert row.status == "partial" and "no TimeStampToken" in (row.reason or "")


def test_timestamp_without_envelope_is_partial(tmp_path: Path) -> None:
    path = tmp_path / "noenv.zip"
    digest = "sha256:" + hashlib.sha256(TSR_VALID).hexdigest()
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(
            "manifest.json",
            json.dumps({"subject": {"run_id": "r"}, "manifest_dsse_tsr_sha256": digest}),
        )
        zf.writestr("manifest.dsse.tsr", TSR_VALID)
    row = timestamp_row("noenv.zip", rc.read_bundle(path)[2])
    assert row.status == "partial" and "is absent" in (row.reason or "")


def test_reads_what_export_evidence_writes(tmp_path: Path, monkeypatch) -> None:
    """Round-trip through the shipped ADR-0030 bundle post-processor (TSA call stubbed)."""
    from novafabric.cli import export_evidence

    path = _bundle(tmp_path)
    monkeypatch.setattr(export_evidence, "add_rfc3161_timestamp", lambda b, _u: _tsr_over(b))
    export_evidence._add_timestamp_to_bundle(path, "https://tsa.example", False)
    _, _, ts = rc.read_bundle(path)
    assert timestamp_row(path.name, ts).status == "complete"


def test_reads_optional_failure_written_by_export_evidence(tmp_path: Path, monkeypatch) -> None:
    from novafabric.cli import export_evidence
    from novafabric.trust._rfc3161 import TimestampError

    def boom(_b: bytes, _u: str) -> bytes:
        raise TimestampError("tsa down")

    path = _bundle(tmp_path)
    monkeypatch.setattr(export_evidence, "add_rfc3161_timestamp", boom)
    export_evidence._add_timestamp_to_bundle(path, "https://tsa.example", True)
    _, _, ts = rc.read_bundle(path)
    row = timestamp_row(path.name, ts)
    assert row.status == "missing" and "tsa down" in (row.reason or "")


@pytest.mark.parametrize("content", [b"not a zip", None, "list", "norun"])
def test_corrupt_bundle_raises(tmp_path: Path, content: object) -> None:
    path = tmp_path / "bad.zip"
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        with zipfile.ZipFile(path, "w") as zf:
            if content == "list":
                zf.writestr("manifest.json", "[]")
            elif content == "norun":
                zf.writestr("manifest.json", json.dumps({"subject": {}}))
            else:
                zf.writestr("other.txt", "x")
    with pytest.raises(rc.CorruptEvidenceError):
        rc.read_bundle(path)


# ---------------------------------------------------------------------------
# WORM
# ---------------------------------------------------------------------------


def _worm(**kw: object) -> WormFacts:
    base: dict[str, object] = {
        "ref": "r",
        "backend_type": "s3",
        "locked_until": NOW + timedelta(days=10),
        "confirmation": "etag",
    }
    base.update(kw)
    return WormFacts.model_validate(base)


def test_worm_rows() -> None:
    assert worm_row("r", None, as_of=NOW).status == "missing"
    ok = worm_row("r", _worm(), as_of=NOW)
    assert ok.status == "complete" and ok.facts["confirmation"] == "etag"
    local = worm_row("r", _worm(backend_type="local", confirmation=None), as_of=NOW)
    assert (local.status, local.reason) == ("partial", LOCAL_WORM_REASON)
    expired = worm_row("r", _worm(locked_until=NOW - timedelta(days=1)), as_of=NOW)
    assert expired.status == "partial" and "expired" in (expired.reason or "")
    bad = worm_row("r", _worm(integrity_ok=False), as_of=NOW)
    assert bad.status == "partial" and "integrity" in (bad.reason or "")


def test_read_local_worm(tmp_path: Path) -> None:
    db = tmp_path / "worm.db"
    LocalWormAdapter(db).put("run-1", b"capsule", retention_days=30)
    LocalWormAdapter(db).put("run-2", b"other", retention_days=30)
    got = rc.read_local_worm(db, ["run-1"])
    assert list(got) == ["run-1"]
    assert got["run-1"].backend_type == "local" and got["run-1"].integrity_ok is True
    assert rc.read_local_worm(tmp_path / "absent.db", ["run-1"]) == {}
    assert not (tmp_path / "absent.db").exists()


def test_read_local_worm_tampered_and_corrupt(tmp_path: Path) -> None:
    db = tmp_path / "worm.db"
    LocalWormAdapter(db).put("run-1", b"capsule", retention_days=30)
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE worm_capsules SET data = ? WHERE capsule_id = 'run-1'", (b"x",))
    assert rc.read_local_worm(db, ["run-1"])["run-1"].integrity_ok is False
    corrupt = tmp_path / "corrupt.db"
    corrupt.write_bytes(b"garbage" * 500)
    with pytest.raises(rc.CorruptEvidenceError):
        rc.read_local_worm(corrupt, ["run-1"])


def _expire(db: Path, run_id: str) -> None:
    """Move a row's stored retention date into the past, as time passing would."""
    past = (NOW - timedelta(days=400)).isoformat()
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE worm_capsules SET locked_until = ? WHERE capsule_id = ?", (past, run_id)
        )


def test_read_local_worm_held_row_has_no_expiry(tmp_path: Path) -> None:
    """A legal hold set by LocalWormAdapter.lock outlives the retention date."""
    db = tmp_path / "worm.db"
    adapter = LocalWormAdapter(db)
    adapter.put("run-1", b"capsule", retention_days=1)
    adapter.put("run-2", b"other", retention_days=1)
    adapter.lock("run-1", "LH-1")
    adapter.lock("run-1", "LH-2")
    _expire(db, "run-1")
    _expire(db, "run-2")
    got = rc.read_local_worm(db, ["run-1", "run-2"])
    held, free = got["run-1"], got["run-2"]
    assert held.locked_until == rc.HELD_INDEFINITELY and held.hold_ids == ["LH-1", "LH-2"]
    assert held.integrity_ok is True
    assert free.locked_until < NOW and free.hold_ids == []
    held_row = worm_row("run-1", held, as_of=NOW)
    assert held_row.facts["legal_hold_ids"] == "LH-1,LH-2"
    assert "no expiry" in held_row.facts["locked_until"]
    assert (held_row.status, held_row.reason) == ("partial", LOCAL_WORM_REASON)
    free_row = worm_row("run-2", free, as_of=NOW)
    assert "expired" in (free_row.reason or "") and "legal_hold_ids" not in free_row.facts


def test_read_local_worm_held_row_with_damaged_date_is_corrupt(tmp_path: Path) -> None:
    """A hold does not mask a damaged stored date: still corrupt evidence (exit 2)."""
    db = tmp_path / "worm.db"
    adapter = LocalWormAdapter(db)
    adapter.put("run-1", b"capsule", retention_days=1)
    adapter.lock("run-1", "LH-1")
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE worm_capsules SET locked_until = 'not-a-date'")
    with pytest.raises(rc.CorruptEvidenceError):
        rc.read_local_worm(db, ["run-1"])


def test_read_local_worm_non_text_hold_ids_is_corrupt(tmp_path: Path) -> None:
    db = tmp_path / "worm.db"
    LocalWormAdapter(db).put("run-1", b"capsule", retention_days=1)
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE worm_capsules SET hold_ids = ?", (b"\x00LH",))
    with pytest.raises(rc.CorruptEvidenceError):
        rc.read_local_worm(db, ["run-1"])


def test_read_local_worm_table_without_hold_ids_column(tmp_path: Path) -> None:
    """A database from before hold_ids existed reads its stored dates as before."""
    db = tmp_path / "worm.db"
    until = (NOW + timedelta(days=5)).isoformat()
    with sqlite3.connect(db) as conn:
        conn.execute(
            "CREATE TABLE worm_capsules (capsule_id TEXT PRIMARY KEY, data BLOB NOT NULL,"
            " sha256 TEXT NOT NULL, locked_until TEXT NOT NULL)"
        )
        conn.execute(
            "INSERT INTO worm_capsules VALUES (?, ?, ?, ?)",
            ("run-1", b"c", hashlib.sha256(b"c").hexdigest(), until),
        )
    got = rc.read_local_worm(db, ["run-1"])["run-1"]
    assert got.locked_until == datetime.fromisoformat(until) and got.hold_ids == []


def test_collect_held_row_wins_over_later_unheld_copy(tmp_path: Path) -> None:
    """Across worm.db copies the held one wins: its lock has no expiry."""
    held_db, other_db = tmp_path / "a" / "worm.db", tmp_path / "b" / "worm.db"
    LocalWormAdapter(held_db).put("run-1", b"c", retention_days=1)
    LocalWormAdapter(held_db).lock("run-1", "LH-9")
    _expire(held_db, "run-1")
    LocalWormAdapter(other_db).put("run-1", b"c", retention_days=3650)
    facts = rc.collect_bundle_facts(
        [_bundle(tmp_path)],
        worm_dbs=[other_db, held_db],
        worm_receipts=None,
        audit_log=tmp_path / "absent-audit.jsonl",
    )
    worm = facts[0].worm
    assert worm is not None and worm.hold_ids == ["LH-9"]
    assert worm.locked_until == rc.HELD_INDEFINITELY


@pytest.mark.parametrize("local_lock", [False, True], ids=["receipt-only", "with-local-lock"])
def test_a_receipt_without_a_lock_is_reported_as_found(tmp_path: Path, local_lock: bool) -> None:
    receipts = tmp_path / "receipts.json"
    receipts.write_text(json.dumps({
        "capsule_id": "run-1",
        "backend_type": "gcs",
        "locked_until": None,
        "backend_confirmation_token": "1",
    }))
    db = tmp_path / "worm.db"
    if local_lock:
        LocalWormAdapter(db).put("run-1", b"c", retention_days=3650)
    [facts] = rc.collect_bundle_facts(
        [_bundle(tmp_path)],
        worm_db=db,
        worm_receipts=receipts,
        audit_log=tmp_path / "absent-audit.jsonl",
    )
    row = worm_row("run-1", facts.worm, as_of=NOW)
    if local_lock:
        assert facts.worm is not None and facts.worm.backend_type == "local"
    else:
        assert row.status == "missing"
        assert "was found but records no lock" in (row.reason or "")


def test_read_worm_receipts(tmp_path: Path) -> None:
    receipt = {
        "capsule_id": "run-1",
        "backend_type": "s3",
        "locked_until": "2030-01-01T00:00:00+00:00",
        "backend_confirmation_token": "etag-1",
    }
    single = tmp_path / "one.json"
    single.write_text(json.dumps(receipt))
    assert rc.read_worm_receipts(single)["run-1"].confirmation == "etag-1"
    many = tmp_path / "many.json"
    many.write_text(json.dumps([receipt, {**receipt, "capsule_id": "run-2"}]))
    assert set(rc.read_worm_receipts(many)) == {"run-1", "run-2"}
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"capsule_id": "x"}))
    with pytest.raises(rc.CorruptEvidenceError):
        rc.read_worm_receipts(bad)


# ---------------------------------------------------------------------------
# Registry posture: retention policy + legal hold
# ---------------------------------------------------------------------------


def test_policy_and_hold_posture(tmp_path: Path) -> None:
    (tmp_path / "retention-policy.yaml").write_text(
        "registry: prod\nretention_days: 2190\ndeletion_mode: prohibited\n"
        "jurisdiction: US\nlegal_hold_ids: [h1]\n"
    )
    (tmp_path / "holds.jsonl").write_text(
        json.dumps({"hold_id": "h1", "reason": "sec", "released_at": None})
        + "\n\n"
        + json.dumps({"hold_id": "h0", "reason": "old", "released_at": "2026-01-01"})
        + "\n"
    )
    p = policy_row("prod", rc.read_policy(tmp_path))
    assert p.status == "complete" and p.facts["retention_days"] == "2190"
    assert p.facts["deletion_mode"] == "prohibited"
    h = hold_row("prod", rc.read_holds(tmp_path))
    assert h.status == "complete"
    assert h.facts["active_hold_ids"] == "h1" and h.facts["released_hold_ids"] == "h0"


def test_posture_absent(tmp_path: Path) -> None:
    assert rc.read_policy(tmp_path) is None
    assert policy_row("prod", None).status == "missing"
    assert policy_row(None, None).status == "missing"
    assert hold_row(None, None).status == "missing"
    h = hold_row("prod", rc.read_holds(tmp_path))
    assert h.status == "complete" and "absent" in h.facts["hold_record"]


def test_corrupt_policy_and_holds_raise(tmp_path: Path) -> None:
    (tmp_path / "retention-policy.yaml").write_text("registry: prod\n")  # no retention_days
    with pytest.raises(rc.CorruptEvidenceError):
        rc.read_policy(tmp_path)
    (tmp_path / "retention-policy.yaml").write_text("a: [unclosed\n")
    with pytest.raises(rc.CorruptEvidenceError):
        rc.read_policy(tmp_path)
    (tmp_path / "holds.jsonl").write_text("{not json}\n")
    with pytest.raises(rc.CorruptEvidenceError):
        rc.read_holds(tmp_path)


# ---------------------------------------------------------------------------
# Audit trail
# ---------------------------------------------------------------------------


def test_audit_rows(tmp_path: Path) -> None:
    log_path = tmp_path / "audit.jsonl"
    log = AuditLog(log_path)
    log.append(AuditEventType.RETENTION_ACTION, "cron", "run-1", {"a": 1})
    log.append(AuditEventType.CAPSULE_DELETE, "cli", "other-run")
    index = rc.AuditIndex(log_path)
    ok = audit_row("run-1", index.facts_for(["run-1"]), log_ref=None)
    assert ok.status == "complete" and ok.facts["event_types"] == "retention.action"
    none = audit_row("run-9", index.facts_for(["run-9"]), log_ref=None)
    assert none.status == "missing" and "run-9" in (none.reason or "")
    assert "at /x" in (audit_row("r", None, log_ref="/x").reason or "")


def test_audit_chain_break_and_parse_error(tmp_path: Path) -> None:
    log_path = tmp_path / "audit.jsonl"
    log = AuditLog(log_path)
    log.append(AuditEventType.RETENTION_ACTION, "cron", "run-1")
    lines = log_path.read_text().splitlines()
    tampered = json.loads(lines[0])
    tampered["actor"] = "mallory"
    log_path.write_text(json.dumps(tampered) + "\n")
    row = audit_row("run-1", rc.AuditIndex(log_path).facts_for(["run-1"]), log_ref=None)
    assert row.status == "partial" and "hash chain" in (row.reason or "")
    log_path.write_text("{}\n")
    row = audit_row("run-1", rc.AuditIndex(log_path).facts_for(["run-1"]), log_ref=None)
    assert row.status == "partial" and "could not be fully parsed" in (row.reason or "")


def test_audit_facts_parse_error_without_entries() -> None:
    facts = AuditFacts(ref="x", parse_error="bad")
    assert audit_row("r", facts, log_ref=None).status == "partial"


# ---------------------------------------------------------------------------
# End-to-end assembly
# ---------------------------------------------------------------------------


def test_collect_and_build(tmp_path: Path) -> None:
    b1 = _bundle(tmp_path, "b1.zip", run_id="run-1", tsr=TSR_VALID)
    b2 = _bundle(tmp_path, "b2.zip", run_id="run-2")
    worm_db = tmp_path / "worm.db"
    LocalWormAdapter(worm_db).put("run-1", b"c", retention_days=30)
    LocalWormAdapter(worm_db).put("run-2", b"c", retention_days=30)
    receipts = tmp_path / "r.json"
    receipts.write_text(
        json.dumps(
            {
                "capsule_id": "run-2",
                "backend_type": "s3",
                "locked_until": "2099-01-01T00:00:00+00:00",
                "backend_confirmation_token": "e",
            }
        )
    )
    log_path = tmp_path / "audit.jsonl"
    AuditLog(log_path).append(AuditEventType.RETENTION_ACTION, "cron", "BND1")
    facts = rc.collect_bundle_facts(
        [b1, b2], worm_db=worm_db, worm_receipts=receipts, audit_log=log_path
    )
    att = build_retention_attestation(
        regime=Regime.mifid,
        as_of=datetime.now(UTC),
        registry=None,
        policy=None,
        holds=None,
        bundles=facts,
    )
    assert att.regime == REGIME_TEXT[Regime.mifid]
    rows1 = {r.element: r for r in att.artifacts[0].rows}
    rows2 = {r.element: r for r in att.artifacts[1].rows}
    assert rows1["worm_lock"].status == "partial"  # local adapter only
    assert rows2["worm_lock"].status == "complete"  # cloud receipt wins
    assert rows1["trusted_timestamp"].status == "complete"
    assert rows2["trusted_timestamp"].status == "missing"
    assert rows1["audit_trail"].status == "complete"  # matched on bundle_id
    assert sum(att.summary.values()) == 2 + 3 * 2
    dumped = json.dumps(att.model_dump(mode="json"))
    for forbidden in ('"compliant"', '"verdict"', '"rating"'):
        assert forbidden not in dumped


def test_collect_without_audit_log(tmp_path: Path) -> None:
    facts = rc.collect_bundle_facts(
        [_bundle(tmp_path)], worm_db=None, worm_receipts=None, audit_log=tmp_path / "none.jsonl"
    )
    assert facts[0].audit is None and facts[0].worm is None
    assert not (tmp_path / "none.jsonl").exists()


def test_naive_as_of_rejected() -> None:
    with pytest.raises(ValueError):
        build_retention_attestation(
            regime=Regime.sec_17a_4,
            as_of=datetime(2026, 1, 1),
            registry=None,
            policy=None,
            holds=None,
            bundles=[],
        )


def test_bundle_facts_model_roundtrip() -> None:
    bf = BundleFacts(bundle="x", run_id="r", timestamp=TimestampFacts())
    assert bf.worm is None and bf.timestamp.tsr_present is False


def test_cli_regime_option_mirrors_model() -> None:
    from novafabric.cli.export_retention import RegimeOption

    assert {o.value for o in RegimeOption} == {r.value for r in Regime}


# ---------------------------------------------------------------------------
# Render-only: never write the WORM store; bounded bundle reads (reviewer regressions)
# ---------------------------------------------------------------------------


def _snapshot(path: Path) -> tuple[bytes, int]:
    return path.read_bytes(), path.stat().st_mtime_ns


def test_read_local_worm_leaves_db_untouched(tmp_path: Path) -> None:
    odd = tmp_path / "w?mode=rwc#x"
    odd.mkdir()
    db = odd / "worm.db"
    LocalWormAdapter(db).put("run-1", b"capsule", retention_days=30)
    before = _snapshot(db)
    got = rc.read_local_worm(db, ["run-1", "run-1", "absent"])
    assert list(got) == ["run-1"] and got["run-1"].integrity_ok is True
    assert _snapshot(db) == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["w?mode=rwc#x"]


def test_read_local_worm_without_table_creates_nothing(tmp_path: Path) -> None:
    db = tmp_path / "worm.db"
    sqlite3.connect(db).execute("CREATE TABLE t (x)").connection.close()
    before = _snapshot(db)
    assert rc.read_local_worm(db, ["run-1"]) == {}
    assert _snapshot(db) == before  # no worm_capsules DDL


def test_read_local_worm_missing_parent_not_created(tmp_path: Path) -> None:
    db = tmp_path / "nope" / "worm.db"
    assert rc.read_local_worm(db, ["run-1"]) == {}
    assert not db.parent.exists()


def test_oversize_manifest_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _bundle(tmp_path)
    monkeypatch.setattr(rc, "_MANIFEST_MAX_BYTES", 16)
    with pytest.raises(rc.CorruptEvidenceError, match="limit"):
        rc.read_bundle(path)


def test_oversize_tsr_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _bundle(tmp_path, tsr=TSR_GRANTED)
    monkeypatch.setattr(rc, "_TSR_MAX_BYTES", len(TSR_GRANTED) - 1)
    with pytest.raises(rc.CorruptEvidenceError, match="manifest.dsse.tsr"):
        rc.read_bundle(path)
    monkeypatch.setattr(rc, "_TSR_MAX_BYTES", len(TSR_GRANTED))
    assert rc.read_bundle(path)[2].tsr_present is True


def test_a_bzip2_member_is_refused_not_inflated(tmp_path: Path) -> None:
    path = tmp_path / "bomb.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"subject": {"run_id": "r"}}))
        zf.writestr("manifest.dsse.tsr", b" " * (64 * 1024 * 1024), zipfile.ZIP_BZIP2)
    _understate(path, "manifest.dsse.tsr", 10)

    tracemalloc.start()
    try:
        with pytest.raises(rc.CorruptEvidenceError, match="compression method"):
            rc.read_bundle(path)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()

    assert peak < 8 * 1024 * 1024, peak


def _understate(path: Path, name: str, told: int) -> None:
    """Declare *told* bytes for *name* in both headers (offset 22 local, 24 central)."""
    raw = bytearray(path.read_bytes())
    with zipfile.ZipFile(path) as zf:
        local = zf.getinfo(name).header_offset
    for at in (local + 22, raw.rindex(name.encode()) - 46 + 24):
        raw[at : at + 4] = told.to_bytes(4, "little")
    path.write_bytes(bytes(raw))
