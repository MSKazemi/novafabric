"""What a seal entry records about the run: its ``run_id`` and evidence digests.

Both keys are optional and additive. The leaf is the canonical JSON of whatever
the entry holds, so entries written before them, and logs that hold such entries,
verify exactly as they did.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from novafabric.trust.novaseal import (
    LOG_INCLUSION_LOCAL,
    KeyConfig,
    NovaSeal,
    SealBundle,
    verify_seal_dir,
)
from novafabric.trust.novaseal.merkle import MerkleLog, PostgresMerkleLog

from ._x509_pki import make_pki

RUN_ID = "run-2026-0001"
OLD_ENTRY: dict[str, object] = {"capsule_id": "a" * 64, "keyid": "b" * 64, "has_tsr": False}


def _digest(n: int) -> str:
    return f"sha256:{n:064x}"


@pytest.fixture
def seal_one(tmp_path: Path) -> Any:
    pki = make_pki("run-identity")
    (tmp_path / "k.pem").write_bytes(pki.leaf.key_pem)
    (tmp_path / "c.pem").write_bytes(pki.leaf.cert_pem)
    config = KeyConfig(
        profile="local", key_path=str(tmp_path / "k.pem"), cert_path=str(tmp_path / "c.pem")
    )

    def _seal(manifest: dict[str, object]) -> SealBundle:
        with NovaSeal(config=config, tsa_url="", db_path=str(tmp_path / "log.db")) as seal:
            return seal.seal(manifest)

    return _seal


def _entry(bundle: SealBundle) -> dict[str, Any]:
    entry = bundle.log_entry["entry"]
    assert isinstance(entry, dict)
    return entry


def _verify(bundle: SealBundle, seal_dir: Path, db: Path) -> Any:
    seal_dir.mkdir()
    (seal_dir / "manifest.dsse").write_bytes(bundle.dsse_envelope)
    (seal_dir / "manifest.dsse.tsr").write_bytes(bundle.tsr)
    (seal_dir / "log-entry.json").write_text(json.dumps(bundle.log_entry, indent=2))
    log = MerkleLog(db, read_only=True)
    try:
        return verify_seal_dir(seal_dir, merkle_log=log)
    finally:
        log.close()


def test_a_new_entry_records_the_run_id(seal_one: Any, tmp_path: Path) -> None:
    bundle = seal_one({"run_id": RUN_ID})

    assert _entry(bundle)["run_id"] == RUN_ID
    result = _verify(bundle, tmp_path / "seal", tmp_path / "log.db")
    assert result.signature_ok and result.log_integrity_ok, result.errors
    assert result.log_inclusion == LOG_INCLUSION_LOCAL


@pytest.mark.parametrize("run_id", [None, "", 7, ["x"]])
def test_an_entry_has_no_run_id_without_a_usable_one(seal_one: Any, run_id: object) -> None:
    assert set(_entry(seal_one({"run_id": run_id}))) == {"capsule_id", "keyid", "has_tsr"}


def test_a_new_entry_records_the_sealed_evidence_digests(
    seal_one: Any, tmp_path: Path
) -> None:
    evidence = {
        "b.jsonl": {"sha256": _digest(2), "size_bytes": 1},
        "a.jsonl": {"sha256": _digest(1), "size_bytes": 1},
        "copy-of-a.jsonl": {"sha256": _digest(1), "size_bytes": 1},
    }

    bundle = seal_one({"run_id": RUN_ID, "evidence_digests": evidence})

    assert _entry(bundle)["evidence_sha256"] == [_digest(1), _digest(2)]
    result = _verify(bundle, tmp_path / "seal", tmp_path / "log.db")
    assert result.signature_ok and result.log_integrity_ok, result.errors


@pytest.mark.parametrize(
    "evidence",
    [None, {}, [], {"a": "nope"}, {"a": {"sha256": "md5:abc"}}, {"a": {"size_bytes": 1}}],
)
def test_malformed_or_empty_evidence_digests_are_not_recorded(
    seal_one: Any, evidence: object
) -> None:
    assert "evidence_sha256" not in _entry(seal_one({"evidence_digests": evidence}))


def test_too_many_evidence_digests_are_left_out_whole_and_the_seal_verifies(
    seal_one: Any, tmp_path: Path
) -> None:
    # log-entry.json is read up to 4 MiB: an unbounded list would fail a large capsule.
    evidence = {f"f{n}": {"sha256": _digest(n), "size_bytes": 1} for n in range(60_000)}

    bundle = seal_one({"run_id": RUN_ID, "evidence_digests": evidence})

    assert "evidence_sha256" not in _entry(bundle)
    result = _verify(bundle, tmp_path / "seal", tmp_path / "log.db")
    assert result.signature_ok and result.log_integrity_ok, result.errors


def test_a_log_holding_older_entries_still_verifies_after_new_ones(
    seal_one: Any, tmp_path: Path
) -> None:
    db = tmp_path / "log.db"
    log = MerkleLog(db)
    old = log.append(OLD_ENTRY)
    log.close()

    seal_one({"run_id": RUN_ID})

    log = MerkleLog(db, read_only=True)
    try:
        assert log.verify_consistency().consistent
        assert log.get_leaf(0) == OLD_ENTRY
        assert log.get_leaf_hash(0) == old["leaf_hash"]
        assert log.verify_entry(0)
        assert log.has_entry_for_run_id(RUN_ID)
    finally:
        log.close()


def test_run_id_lookup_is_exact(tmp_path: Path) -> None:
    log = MerkleLog(tmp_path / "log.db")
    try:
        log.append(OLD_ENTRY)
        log.append({**OLD_ENTRY, "run_id": RUN_ID})
        log.append({**OLD_ENTRY, "note": "other-run"})

        assert log.has_entry_for_run_id(RUN_ID)
        for other in ("", "run-2026-000", "run-2026-00011", "%", "run-2026-000_", "other-run"):
            assert not log.has_entry_for_run_id(other), other
        assert not log.has_entry_for_run_id(None)  # type: ignore[arg-type]
    finally:
        log.close()


def test_the_postgres_lookup_is_exact_too() -> None:
    # No server here: the rows are what SELECT entry_json returns. The live variant
    # is in test_postgres_merkle.py.
    # An entry that cannot be read: test_an_unreadable_log_entry_is_not_an_absent_one.py.
    rows = [(json.dumps(OLD_ENTRY),), (json.dumps({"run_id": RUN_ID}),)]
    log = PostgresMerkleLog("postgresql://unused")
    log._conn = MagicMock()
    cursor = log._conn.cursor.return_value.__enter__.return_value
    cursor.__iter__.side_effect = lambda: iter(rows)

    assert log.has_entry_for_run_id(RUN_ID)
    assert not log.has_entry_for_run_id("run-2026-000")
    assert log.has_entry_for_capsule_id("a" * 64)
