"""A stored leaf hash that is not a SHA-256 digest is a finding, never an exception."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from typer.testing import CliRunner

from novafabric.backup.restore import _verify_seal_log
from novafabric.cli.seal_propose import seal_app
from novafabric.trust.novaseal.merkle import (
    ROOT_VERSION_V1,
    ROOT_VERSION_V2,
    ConsistencyResult,
    MerkleError,
    MerkleLog,
    PostgresMerkleLog,
    UnreadableLeafError,
)
from seal.test_postgres_log_verify_earlier_heads import _Conn, _conn
from seal.test_root_versions import _v2_capsule, _v2_sealer_log

GOOD = "ab" * 32
#: SQL expressions for the damaged value: text that is not hex, too short, too long, odd,
#: empty, 64 characters with one that is not hex, bytes that are not text, and a blob.
DAMAGE = {
    "not_hex": "'damaged'",
    "short": f"'{GOOD[:-2]}'",
    "long": f"'{GOOD}ab'",
    "odd": f"'{GOOD[:-1]}'",
    "empty": "''",
    "one_character": f"'{GOOD[:-1]}g'",
    "spaces": f"'{GOOD[:-2]}  '",
    "not_text": "CAST(x'ff00ff' AS TEXT)",
    "blob": "x'ff00ff'",
    "text_after_nul": f"CAST(x'{(GOOD + chr(0) + 'x').encode().hex()}' AS TEXT)",
}


def _damaged(
    path: Path, value: str, *, n: int = 5, index: int = 2, version: int = ROOT_VERSION_V2
) -> Path:
    log = MerkleLog(path, root_version=version)
    for i in range(n):
        log.append({"index": i})
    log.close()
    return _damage(path, value, index)


def _damage(path: Path, value: str, index: int) -> Path:
    raw = sqlite3.connect(path)
    raw.execute("DROP TRIGGER reject_leaf_update")
    raw.execute(f"UPDATE leaves SET leaf_hash = {value} WHERE leaf_index = ?", (index,))  # noqa: S608
    raw.commit()
    raw.close()
    return path


def _verify(path: Path) -> ConsistencyResult:
    log = MerkleLog(path, read_only=True)
    try:
        return log.verify_consistency()
    finally:
        log.close()


def _unreadable(errors: list[str]) -> list[str]:
    return [e.split(" has an unreadable hash")[0] for e in errors if "unreadable hash" in e]


@pytest.mark.parametrize("version", [ROOT_VERSION_V1, ROOT_VERSION_V2])
@pytest.mark.parametrize("kind", sorted(DAMAGE))
def test_sqlite_names_the_unreadable_entry(tmp_path: Path, kind: str, version: int) -> None:
    for n, index in [(1, 0), (2, 0), (2, 1), (5, 2), (5, 4)]:
        path = tmp_path / f"{n}-{index}.db"
        result = _verify(_damaged(path, DAMAGE[kind], n=n, index=index, version=version))
        assert not result.consistent
        assert _unreadable(result.errors) == [f"entry {index}"], result.errors
        assert (result.leaf_count, result.root_hash) == (n, "")


def test_heads_before_the_unreadable_entry_are_still_checked(tmp_path: Path) -> None:
    path = _damaged(tmp_path / "m.db", DAMAGE["not_hex"], index=3)
    raw = sqlite3.connect(path)
    raw.execute("UPDATE tree_heads SET root_hash = ? WHERE tree_size = 2", (GOOD,))
    raw.commit()
    raw.close()
    errors = _verify(path).errors
    assert _unreadable(errors) == ["entry 3"]
    assert any(e.startswith("root mismatch at size 2:") for e in errors), errors


def _postgres(conn: _Conn) -> PostgresMerkleLog:
    log = PostgresMerkleLog("postgresql://unused/unused")
    log._conn = conn  # type: ignore[assignment]
    log._resolved_root_version = ROOT_VERSION_V2
    return log


@pytest.mark.parametrize("value", ["damaged", GOOD[:-2], GOOD + "ab", "", GOOD[:-1] + "g"])
def test_postgres_names_the_unreadable_entry(value: str) -> None:
    for full in (False, True):
        for n, position in [(1, 0), (2, 0), (2, 1), (5, 2)]:
            conn = _conn(n)
            index, _, body = conn.leaves[position]
            conn.leaves[position] = (index, value, body)
            result = _postgres(conn).verify_consistency(full=full)
            assert not result.consistent
            assert _unreadable(result.errors) == [f"entry {index}"], result.errors
            assert result.root_hash == ""


def test_postgres_names_the_stored_index_of_a_log_with_gaps() -> None:
    conn = _conn(3)
    conn.leaves[2] = (40, "damaged", conn.leaves[2][2])
    assert _unreadable(_postgres(conn).verify_consistency().errors) == ["entry 40"]


@pytest.mark.parametrize("kind", ["not_hex", "short", "not_text"])
def test_proofs_and_appends_raise_the_documented_error(tmp_path: Path, kind: str) -> None:
    """``nova verify``, ``nova ledger verify`` and sealing handle ``MerkleError`` only."""
    log = MerkleLog(_damaged(tmp_path / "m.db", DAMAGE[kind]))
    calls: list[Any] = [
        lambda: log.verify_entry(0),
        lambda: log.get_inclusion_proof(0),
        lambda: log.compute_root_at_size(5),
        lambda: log.consistency_proof(2),
        lambda: log.get_leaf_hash(2),
        lambda: log.append({"index": 5}),
    ]
    for call in calls:
        with pytest.raises(MerkleError, match="unreadable hash"):
            call()
    assert log.tree_size() == 5, "a refused append stored its leaf"
    # What lies before the damage can still be proved.
    assert log.compute_root_at_size(2) == log.root_at_size(2)
    assert log.consistency_proof(1, 2)["new_size"] == 2
    log.close()


@pytest.mark.parametrize("kind", ["not_hex", "short", "not_text"])
@pytest.mark.parametrize("index", [0, 2])
def test_a_capsule_is_not_verified_against_a_log_it_cannot_read(
    tmp_path: Path, kind: str, index: int
) -> None:
    from novafabric.trust.novaseal import LOG_INCLUSION_FAILED, verify_seal_dir

    capsule = _v2_capsule(tmp_path)
    _v2_sealer_log(tmp_path / "s.db", 3).close()
    log = MerkleLog(_damage(tmp_path / "s.db", DAMAGE[kind], index), read_only=True)
    result = verify_seal_dir(capsule / ".seal", merkle_log=log)
    log.close()
    assert not result.valid
    assert result.log_inclusion == LOG_INCLUSION_FAILED, result.log_notes


@pytest.mark.parametrize("kind", ["not_hex", "short", "not_text"])
def test_a_checkpoint_is_not_verified_against_a_log_it_cannot_read(
    tmp_path: Path, kind: str
) -> None:
    from ledger.test_verify_merkle import _logged_capsule, _verify_fn

    from novafabric.evidence.signing import LocalSigner, generate_keypair
    from novafabric.trust.ledger._verify import LedgerExit, verify_ledger

    signer = LocalSigner(generate_keypair(tmp_path / "keys")[0])
    capsule = _logged_capsule(tmp_path, signer)
    log = MerkleLog(_damage(tmp_path / "merkle.db", DAMAGE[kind], 0), read_only=True)
    verdict = verify_ledger(capsule, None, _verify_fn(signer), merkle_log=log)
    log.close()
    assert verdict.exit == LedgerExit.MERKLE_FAILURE
    assert any("unreadable hash" in reason for reason in verdict.reasons), verdict.reasons


@pytest.mark.parametrize("kind", ["not_hex", "short", "not_text"])
def test_the_command_and_the_restore_check_report_it(tmp_path: Path, kind: str) -> None:
    path = _damaged(tmp_path / "novaseal-merkle.db", DAMAGE[kind])
    result = CliRunner().invoke(
        seal_app, ["log", "verify", "--db", str(path)], env={"COLUMNS": "200", "NO_COLOR": "1"}
    )
    assert result.exit_code == 1, result.output
    assert "Consistency: FAILED" in result.output
    assert "entry 2 has an unreadable hash" in result.output
    assert "Root hash:   (empty)" not in result.output

    step = _verify_seal_log(tmp_path)
    assert not step.ok
    assert "entry 2 has an unreadable hash" in step.detail


@pytest.mark.parametrize("kind", ["not_hex", "short", "not_text"])
def test_the_server_route_reports_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    path = _damaged(tmp_path / "m.db", DAMAGE[kind])
    monkeypatch.setenv("NOVAFABRIC_SEAL_DB_PATH", str(path))
    (tmp_path / "runs").mkdir()
    app = create_app(token="t", capsule_dir=tmp_path / "runs", db_path=tmp_path / "r.db")
    response = TestClient(app, raise_server_exceptions=False).get(
        "/api/seal/log/verify",
        headers={"host": "127.0.0.1:4321", "Authorization": "Bearer t"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["consistent"] is False
    assert _unreadable(body["errors"]) == ["entry 2"]


@pytest.mark.parametrize("sealed_again", [False, True])
def test_a_capsule_whose_own_entry_is_damaged_is_told_so(
    tmp_path: Path, sealed_again: bool
) -> None:
    """Not that the log was "rolled back or replaced": the entry is there, unreadable."""
    from novafabric.trust.novaseal import (
        SEALER_LOG_ENTRY_FOUND,
        SEALER_LOG_MISSING,
        verify_seal_dir,
    )

    capsule = _v2_capsule(tmp_path)
    own = json.loads((capsule / ".seal" / "log-entry.json").read_text())["leaf_index"]
    # The entry after it is the same capsule, sealed a second time.
    _v2_sealer_log(tmp_path / "s.db", own + 1 + sealed_again).close()
    log = MerkleLog(tmp_path / "s.db", read_only=True)
    assert verify_seal_dir(capsule / ".seal", merkle_log=log).valid
    log.close()

    log = MerkleLog(_damage(tmp_path / "s.db", DAMAGE["not_hex"], own), read_only=True)
    result = verify_seal_dir(capsule / ".seal", merkle_log=log)
    log.close()
    said = " ".join(result.errors)
    assert not result.valid
    assert result.sealer_log == (SEALER_LOG_ENTRY_FOUND if sealed_again else SEALER_LOG_MISSING)
    assert f"entry {own} of the sealer's local Merkle log" in said and "unreadable hash" in said
    assert "rolled back" not in said and "is not in the local Merkle log" not in said
    assert "not at" not in said


def test_postgres_names_an_unreadable_hash_it_is_asked_for() -> None:
    log = PostgresMerkleLog("postgresql://unused/unused")
    log._conn = MagicMock()
    cursor = log._conn.cursor.return_value.__enter__.return_value
    cursor.fetchone.return_value = ("damaged",)
    with pytest.raises(UnreadableLeafError, match="entry 2 has an unreadable hash"):
        log.get_leaf_hash(2)
    cursor.fetchone.return_value = (GOOD,)
    assert log.get_leaf_hash(2) == GOOD


def test_a_log_that_never_held_the_capsule_is_still_called_that(tmp_path: Path) -> None:
    from novafabric.trust.novaseal import verify_seal_dir

    capsule = _v2_capsule(tmp_path)
    own = json.loads((capsule / ".seal" / "log-entry.json").read_text())["leaf_index"]
    log = _v2_sealer_log(tmp_path / "s.db", own)  # every entry before it
    said = " ".join(verify_seal_dir(capsule / ".seal", merkle_log=log).errors)
    log.close()
    assert "is not in the local Merkle log" in said
