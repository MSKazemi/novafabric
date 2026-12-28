"""Tests for first-class API keys (ADR-0193 Track 1 first slice, experimental).

Covers:
- key format `nvfk_<key_id>_<secret>` and shown-once semantics
- hash-only storage: the secret never appears in the DB file, logs, or audit log
- constant-time verification (hmac.compare_digest on the sha256 hex digests)
- revoked / expired keys are rejected immediately
- role scoping flows through the existing RBAC route checks
- the `nvfk_` secret-scanner rule fires on a seeded key in capsule text
- CLI smoke: create prints once, list hides secrets, revoke works
"""

from __future__ import annotations

import hashlib
import hmac as hmac_module
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.audit import AuditLog  # noqa: E402
from novafabric.server.api_keys import (  # noqa: E402
    KEY_PREFIX,
    InvalidRoleError,
    RevokedKeyError,
    create_key,
    key_status,
    list_keys,
    parse_key,
    revoke_key,
    rotate_key,
    verify_key,
)
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402

TEST_TOKEN = "test-local-token-adr0193"


@pytest.fixture(autouse=True)
def _tmp_audit_log(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Redirect the hash-chained audit log to a per-test file."""
    path = tmp_path / "audit.jsonl"

    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(path))
    return path


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "registry.db"


def extract_keys(output: str) -> list[str]:
    """Return every ``nvfk_`` token in CLI output.

    Positional extraction (``output.splitlines()[-1]``) was the shape of two
    full-suite-only flakes in this file. It assumes the key is the final line,
    which any trailing output breaks — and under xdist that is not fully in
    this test's control: a logging handler installed globally by another test
    file is enough. Matching the token by its own format is correct regardless
    of what else the command printed, and lets callers assert the key appears
    exactly once rather than merely somewhere.
    """
    return [
        token for line in output.splitlines() for token in line.split() if token.startswith("nvfk_")
    ]


def extract_one_key(output: str) -> str:
    """Return the single ``nvfk_`` token in CLI output, asserting uniqueness."""
    keys = extract_keys(output)
    assert len(keys) == 1, (
        f"expected exactly one nvfk_ token, found {len(keys)}.\nOutput:\n{output}"
    )
    return keys[0]


def _audit_path(tmp_path: Path) -> Path:
    return tmp_path / "audit.jsonl"


# ---------------------------------------------------------------------------
# Format + shown-once
# ---------------------------------------------------------------------------


class TestKeyFormat:
    def test_create_returns_prefixed_key(self, db: Path) -> None:
        key, record = create_key("alice@example.com", ["reader"], actor="test", db_path=db)
        assert key.startswith(KEY_PREFIX)
        key_id, secret = parse_key(key)  # type: ignore[misc]
        assert len(key_id) == 8
        assert len(secret) >= 30
        assert record["key_id"] == key_id

    def test_parse_key_positional(self) -> None:
        # key_id may itself contain '_' (urlsafe alphabet) — parsing is positional.
        assert parse_key("nvfk_ab_cd_ef_SECRETSECRETSECRET") == ("ab_cd_ef", "SECRETSECRETSECRET")

    def test_parse_key_rejects_malformed(self) -> None:
        assert parse_key("not-a-key") is None
        assert parse_key("nvfk_short") is None
        assert parse_key("nvfk_abcdefghXnosecondseparator") is None
        assert parse_key("nvfk_abcdefgh_") is None

    def test_create_rejects_unknown_role(self, db: Path) -> None:
        with pytest.raises(InvalidRoleError):
            create_key("alice@example.com", ["root"], actor="test", db_path=db)

    def test_create_rejects_empty_roles(self, db: Path) -> None:
        with pytest.raises(InvalidRoleError):
            create_key("alice@example.com", [], actor="test", db_path=db)

    @pytest.mark.parametrize("workspace", ["", "  ", "\t\n"])
    def test_create_refuses_a_blank_workspace_and_stores_nothing(
        self, db: Path, _tmp_audit_log: Path, workspace: str
    ) -> None:
        from novafabric.server.api_keys import BlankWorkspaceError

        with pytest.raises(BlankWorkspaceError, match="workspace name is empty"):
            create_key("a", ["reader"], actor="test", workspace=workspace, db_path=db)
        assert list_keys(db_path=db) == []
        assert not _tmp_audit_log.exists()

    def test_create_takes_a_workspace_that_does_not_exist_yet(self, db: Path) -> None:
        _, record = create_key("a", ["reader"], actor="test", workspace="later", db_path=db)
        assert record["workspace"] == "later"


# ---------------------------------------------------------------------------
# Hash-only storage: secret never persisted or logged
# ---------------------------------------------------------------------------


class TestSecretNeverPersisted:
    def test_secret_absent_from_db_bytes(self, db: Path, tmp_path: Path) -> None:
        key, _ = create_key("alice@example.com", ["reader"], actor="test", db_path=db)
        _, secret = parse_key(key)  # type: ignore[misc]
        raw = db.read_bytes()
        assert secret.encode() not in raw
        assert key.encode() not in raw
        # ... but the sha256 of the secret IS stored (hash-only storage).
        digest = hashlib.sha256(secret.encode()).hexdigest()
        rows = sqlite3.connect(str(db)).execute("SELECT secret_sha256 FROM api_keys").fetchall()
        assert [(digest,)] == rows

    def test_secret_absent_from_logs(self, db: Path, caplog: pytest.LogCaptureFixture) -> None:
        import logging

        with caplog.at_level(logging.DEBUG):
            key, _ = create_key("alice@example.com", ["reader"], actor="test", db_path=db)
            verify_key(key, db_path=db)
        _, secret = parse_key(key)  # type: ignore[misc]
        assert secret not in caplog.text
        assert key not in caplog.text

    def test_secret_absent_from_audit_log(self, db: Path, tmp_path: Path) -> None:
        key, record = create_key("alice@example.com", ["reader"], actor="test", db_path=db)
        revoke_key(record["key_id"], actor="test", db_path=db)
        _, secret = parse_key(key)  # type: ignore[misc]
        audit_raw = _audit_path(tmp_path).read_text()
        assert secret not in audit_raw
        digest = hashlib.sha256(secret.encode()).hexdigest()
        assert digest not in audit_raw  # never hashes either (ADR-0193 D5)


# ---------------------------------------------------------------------------
# Verification
# ---------------------------------------------------------------------------


class TestVerifyKey:
    def test_valid_key_returns_principal_and_roles(self, db: Path) -> None:
        key, _ = create_key("svc:ci-bot", ["reader", "writer"], actor="test", db_path=db)
        ctx = verify_key(key, db_path=db)
        assert ctx is not None
        assert ctx.subject == "svc:ci-bot"
        assert sorted(ctx.roles) == ["reader", "writer"]

    def test_wrong_secret_rejected(self, db: Path) -> None:
        key, record = create_key("alice@example.com", ["reader"], actor="test", db_path=db)
        forged = f"nvfk_{record['key_id']}_{'x' * 43}"
        assert verify_key(forged, db_path=db) is None

    def test_unknown_key_id_rejected(self, db: Path) -> None:
        create_key("alice@example.com", ["reader"], actor="test", db_path=db)
        assert verify_key(f"nvfk_zzzzzzzz_{'x' * 43}", db_path=db) is None

    def test_malformed_key_rejected(self, db: Path) -> None:
        assert verify_key("nvfk_garbage", db_path=db) is None
        assert verify_key("", db_path=db) is None

    def test_verify_uses_constant_time_compare(self, db: Path) -> None:
        key, _ = create_key("alice@example.com", ["reader"], actor="test", db_path=db)
        with patch(
            "novafabric.server.api_keys.hmac.compare_digest",
            wraps=hmac_module.compare_digest,
        ) as cmp:
            assert verify_key(key, db_path=db) is not None
        assert cmp.called

    def test_revoked_key_rejected_immediately(self, db: Path) -> None:
        key, record = create_key("alice@example.com", ["reader"], actor="test", db_path=db)
        assert verify_key(key, db_path=db) is not None
        revoke_key(record["key_id"], actor="test", db_path=db)
        assert verify_key(key, db_path=db) is None

    def test_expired_key_rejected(self, db: Path) -> None:
        key, record = create_key(
            "alice@example.com",
            ["reader"],
            actor="test",
            db_path=db,
            expires_in_days=30,
        )
        # Backdate the expiry directly in the store.
        past = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        conn = sqlite3.connect(str(db))
        conn.execute(
            "UPDATE api_keys SET expires_at = ? WHERE key_id = ?",
            (past, record["key_id"]),
        )
        conn.commit()
        conn.close()
        assert verify_key(key, db_path=db) is None

    def test_revoke_unknown_key_raises(self, db: Path) -> None:
        with pytest.raises(KeyError):
            revoke_key("nosuchid", actor="test", db_path=db)

    @pytest.mark.parametrize(
        "stored",
        [
            '{"admin": 1}', '"admin"', '["admin", 1]', '[["admin"]]', "[null]", "null", "1",
            "admin", "", "[" * 100_000,
        ],
    )
    def test_roles_that_are_not_a_list_of_strings_grant_nothing(
        self, db: Path, stored: str, caplog: pytest.LogCaptureFixture
    ) -> None:
        damaged, record = create_key("alice@x", ["admin"], actor="test", db_path=db)
        other, _ = create_key("bob@x", ["reader"], actor="test", db_path=db)
        conn = sqlite3.connect(str(db))
        conn.execute(
            "UPDATE api_keys SET roles = ? WHERE key_id = ?", (stored, record["key_id"])
        )
        conn.commit()
        conn.close()
        with caplog.at_level("WARNING", logger="novafabric"):
            assert verify_key(damaged, db_path=db) is None
        assert record["key_id"] in caplog.text
        assert damaged not in caplog.text
        ctx = verify_key(other, db_path=db)
        assert ctx is not None and ctx.roles == ["reader"]
        # A refused key is not a used key.
        conn = sqlite3.connect(str(db))
        used = conn.execute(
            "SELECT last_used_at FROM api_keys WHERE key_id = ?", (record["key_id"],)
        ).fetchone()
        conn.close()
        assert used == (None,)


# ---------------------------------------------------------------------------
# list_keys — never secrets, never hashes
# ---------------------------------------------------------------------------


class TestListKeys:
    def test_list_returns_metadata_without_secrets(self, db: Path) -> None:
        key, record = create_key(
            "alice@example.com",
            ["reader"],
            actor="test",
            db_path=db,
            workspace="ml-team",
        )
        _, secret = parse_key(key)  # type: ignore[misc]
        rows = list_keys(db_path=db)
        assert len(rows) == 1
        row = rows[0]
        assert row["key_id"] == record["key_id"]
        assert row["owner"] == "alice@example.com"
        assert row["roles"] == ["reader"]
        assert row["workspace"] == "ml-team"
        assert row["revoked_at"] is None
        dumped = json.dumps(rows)
        assert "secret_sha256" not in dumped
        assert secret not in dumped
        assert hashlib.sha256(secret.encode()).hexdigest() not in dumped


# ---------------------------------------------------------------------------
# Audit trail (ADR-0193 D5)
# ---------------------------------------------------------------------------


class TestAudit:
    def test_create_and_revoke_are_audited(self, db: Path, tmp_path: Path) -> None:
        _, record = create_key(
            "alice@example.com", ["reader"], actor="admin@example.com", db_path=db
        )
        revoke_key(record["key_id"], actor="admin@example.com", db_path=db)

        log = AuditLog(_audit_path(tmp_path))
        assert log.verify() == []  # chain intact
        entries = log.query(resource_id=record["key_id"])
        types = [e.event_type.value for e in entries]
        assert types == ["api_key.create", "api_key.revoke"]
        assert all(e.actor == "admin@example.com" for e in entries)


# ---------------------------------------------------------------------------
# Rotation (ADR-0193 D3, slice 2)
# ---------------------------------------------------------------------------


class TestRotate:
    def test_rotate_creates_valid_successor_with_identical_bindings(self, db: Path) -> None:
        _, record = create_key(
            "svc:ci-bot",
            ["reader", "writer"],
            actor="test",
            db_path=db,
            workspace="ml-team",
            expires_in_days=30,
        )
        successor, succ_record = rotate_key(record["key_id"], actor="test", db_path=db)
        # successor is a brand-new, distinct, immediately-valid key
        assert succ_record["key_id"] != record["key_id"]
        ctx = verify_key(successor, db_path=db)
        assert ctx is not None
        assert ctx.subject == "svc:ci-bot"
        assert sorted(ctx.roles) == ["reader", "writer"]
        # identical bindings copied from the predecessor
        assert succ_record["owner"] == "svc:ci-bot"
        assert succ_record["roles"] == ["reader", "writer"]
        assert succ_record["workspace"] == "ml-team"
        assert succ_record["expires_at"] is not None

    def test_predecessor_valid_during_overlap_window(self, db: Path) -> None:
        key, record = create_key("alice@x", ["reader"], actor="test", db_path=db)
        assert verify_key(key, db_path=db) is not None
        rotate_key(record["key_id"], actor="test", db_path=db, overlap_seconds=3600)
        # Both old and new are valid inside the window.
        assert verify_key(key, db_path=db) is not None

    def test_predecessor_rejected_after_window_zero_overlap(self, db: Path) -> None:
        key, record = create_key("alice@x", ["reader"], actor="test", db_path=db)
        rotate_key(record["key_id"], actor="test", db_path=db, overlap_seconds=0)
        # Window already elapsed → predecessor rejected at verify time.
        assert verify_key(key, db_path=db) is None

    def test_predecessor_rejected_after_window_backdated(self, db: Path) -> None:
        key, record = create_key("alice@x", ["reader"], actor="test", db_path=db)
        rotate_key(record["key_id"], actor="test", db_path=db, overlap_seconds=3600)
        past = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
        conn = sqlite3.connect(str(db))
        conn.execute(
            "UPDATE api_keys SET rotate_expires_at = ? WHERE key_id = ?",
            (past, record["key_id"]),
        )
        conn.commit()
        conn.close()
        assert verify_key(key, db_path=db) is None

    def test_rotate_is_audited_on_both_keys(self, db: Path, tmp_path: Path) -> None:
        _, record = create_key("alice@x", ["reader"], actor="admin@x", db_path=db)
        _, succ = rotate_key(record["key_id"], actor="admin@x", db_path=db)

        log = AuditLog(_audit_path(tmp_path))
        assert log.verify() == []
        pred_types = [e.event_type.value for e in log.query(resource_id=record["key_id"])]
        assert "api_key.rotate" in pred_types
        succ_types = [e.event_type.value for e in log.query(resource_id=succ["key_id"])]
        assert "api_key.create" in succ_types

    def test_rotate_records_never_leak_secret(self, db: Path, tmp_path: Path) -> None:
        _, record = create_key("alice@x", ["reader"], actor="test", db_path=db)
        successor, _ = rotate_key(record["key_id"], actor="test", db_path=db)
        _, secret = parse_key(successor)  # type: ignore[misc]
        audit_raw = _audit_path(tmp_path).read_text()
        assert secret not in audit_raw
        assert hashlib.sha256(secret.encode()).hexdigest() not in audit_raw

    def test_rotate_unknown_key_raises(self, db: Path) -> None:
        with pytest.raises(KeyError):
            rotate_key("nosuchid", actor="test", db_path=db)

    def test_rotate_revoked_key_raises(self, db: Path) -> None:
        _, record = create_key("alice@x", ["reader"], actor="test", db_path=db)
        revoke_key(record["key_id"], actor="test", db_path=db)
        with pytest.raises(RevokedKeyError):
            rotate_key(record["key_id"], actor="test", db_path=db)

    def test_rotated_predecessor_status_is_revoked_after_window(self, db: Path) -> None:
        _, record = create_key("alice@x", ["reader"], actor="test", db_path=db)
        rotate_key(record["key_id"], actor="test", db_path=db, overlap_seconds=0)
        rows = {r["key_id"]: r for r in list_keys(db_path=db)}
        assert key_status(rows[record["key_id"]]) == "revoked"

    def test_a_second_rotate_never_revives_the_auto_revoked_predecessor(self, db: Path) -> None:
        # review server-06: a retried rotate reset rotate_expires_at, so the old
        # (possibly leaked) secret verified again and its status read "active".
        old, record = create_key("alice@x", ["reader"], actor="test", db_path=db)
        rotate_key(record["key_id"], actor="test", db_path=db, overlap_seconds=0)
        with pytest.raises(RevokedKeyError, match="already rotated"):
            rotate_key(record["key_id"], actor="test", db_path=db)
        assert verify_key(old, db_path=db) is None
        rows = {r["key_id"]: r for r in list_keys(db_path=db)}
        assert key_status(rows[record["key_id"]]) == "revoked"
        assert len(rows) == 2  # no second successor was minted

    def test_a_predecessor_in_its_overlap_window_cannot_be_rotated_again(self, db: Path) -> None:
        _, record = create_key("alice@x", ["reader"], actor="test", db_path=db)
        successor, _ = rotate_key(record["key_id"], actor="test", db_path=db)
        with pytest.raises(RevokedKeyError, match="already rotated"):
            rotate_key(record["key_id"], actor="test", db_path=db)
        assert verify_key(successor, db_path=db) is not None
        assert len(list_keys(db_path=db)) == 2

    def test_a_rotate_that_loses_a_race_discards_its_successor(
        self, db: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from novafabric.server import api_keys as mod

        _, record = create_key("alice@x", ["reader"], actor="test", db_path=db)
        real_insert = mod._insert_key

        def _lose_then_insert(conn: sqlite3.Connection, **kw: object) -> str:
            # A concurrent rotate claims the predecessor after this one has read it.
            with closing(sqlite3.connect(db)) as winner, winner:
                winner.execute(
                    "UPDATE api_keys SET rotated_to = 'winner' WHERE key_id = ?",
                    (record["key_id"],),
                )
            return real_insert(conn, **kw)  # type: ignore[arg-type]

        monkeypatch.setattr(mod, "_insert_key", _lose_then_insert)
        with pytest.raises(RevokedKeyError, match="already rotated"):
            rotate_key(record["key_id"], actor="test", db_path=db)
        assert [r["key_id"] for r in list_keys(db_path=db)] == [record["key_id"]]


# ---------------------------------------------------------------------------
# Coarse last_used_at tracking (ADR-0193 D4, slice 2)
# ---------------------------------------------------------------------------


class TestLastUsed:
    def _last_used(self, db: Path, key_id: str) -> str | None:
        return {r["key_id"]: r for r in list_keys(db_path=db)}[key_id]["last_used_at"]

    def test_last_used_set_on_first_verify(self, db: Path) -> None:
        key, record = create_key("alice@x", ["reader"], actor="test", db_path=db)
        assert self._last_used(db, record["key_id"]) is None
        assert verify_key(key, db_path=db) is not None
        assert self._last_used(db, record["key_id"]) is not None

    def test_last_used_not_updated_within_interval(self, db: Path) -> None:
        key, record = create_key("alice@x", ["reader"], actor="test", db_path=db)
        verify_key(key, db_path=db, lastused_interval_seconds=86400)
        first = self._last_used(db, record["key_id"])
        # A second verify inside the interval must not rewrite last_used_at.
        verify_key(key, db_path=db, lastused_interval_seconds=86400)
        assert self._last_used(db, record["key_id"]) == first

    def test_last_used_updates_after_interval(self, db: Path) -> None:
        key, record = create_key("alice@x", ["reader"], actor="test", db_path=db)
        verify_key(key, db_path=db, lastused_interval_seconds=86400)
        # Backdate last_used_at beyond the interval, then verify again.
        old = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
        conn = sqlite3.connect(str(db))
        conn.execute(
            "UPDATE api_keys SET last_used_at = ? WHERE key_id = ?",
            (old, record["key_id"]),
        )
        conn.commit()
        conn.close()
        verify_key(key, db_path=db, lastused_interval_seconds=86400)
        assert self._last_used(db, record["key_id"]) != old

    def test_last_used_zero_interval_updates_each_time(self, db: Path) -> None:
        key, record = create_key("alice@x", ["reader"], actor="test", db_path=db)
        verify_key(key, db_path=db, lastused_interval_seconds=0)
        first = self._last_used(db, record["key_id"])
        assert first is not None


def _store(db: Path, key_id: str, column: str, value: str | bytes) -> None:
    conn = sqlite3.connect(str(db))
    conn.execute(
        f"UPDATE api_keys SET {column} = CAST(? AS TEXT) WHERE key_id = ?", (value, key_id)
    )
    conn.commit()
    conn.close()


class TestStoredTimes:
    """A time in a key row that cannot be read, or has no time zone to compare it by."""

    BAD = ["soon", "", "2099-01-01T00:00:00"]

    @pytest.mark.parametrize("stored", BAD)
    @pytest.mark.parametrize("column", ["expires_at", "rotate_expires_at"])
    def test_a_key_with_an_unreadable_end_is_refused(
        self, db: Path, column: str, stored: str, caplog: pytest.LogCaptureFixture
    ) -> None:
        key, record = create_key("alice@x", ["reader"], actor="test", db_path=db)
        _store(db, record["key_id"], column, stored)
        with caplog.at_level("WARNING", logger="novafabric"):
            assert verify_key(key, db_path=db) is None
        assert record["key_id"] in caplog.text
        assert key not in caplog.text

    @pytest.mark.parametrize("stored", BAD)
    def test_an_unreadable_last_use_refuses_no_key_and_is_replaced(
        self, db: Path, stored: str
    ) -> None:
        key, record = create_key("alice@x", ["reader"], actor="test", db_path=db)
        _store(db, record["key_id"], "last_used_at", stored)
        ctx = verify_key(key, db_path=db)
        assert ctx is not None and ctx.roles == ["reader"]
        used = list_keys(db_path=db)[0]["last_used_at"]
        assert datetime.fromisoformat(used).tzinfo is not None

    @pytest.mark.parametrize("stored", BAD)
    def test_a_key_with_an_unreadable_expiry_is_not_rotated(
        self, db: Path, stored: str
    ) -> None:
        from novafabric._stored_record import StoredRecordError

        _, record = create_key("alice@x", ["reader"], actor="test", db_path=db)
        _store(db, record["key_id"], "expires_at", stored)
        with pytest.raises(StoredRecordError):
            rotate_key(record["key_id"], actor="test", db_path=db)
        conn = sqlite3.connect(str(db))
        rows = conn.execute("SELECT key_id, rotated_to FROM api_keys").fetchall()
        conn.close()
        assert rows == [(record["key_id"], None)]

    @pytest.mark.parametrize(
        ("column", "named"),
        [
            ("secret_sha256", False), ("revoked_at", False), ("owner", True), ("roles", True),
            ("workspace", True), ("expires_at", True), ("rotate_expires_at", True),
        ],
    )
    def test_a_key_with_a_field_that_is_not_text_is_refused_alone(
        self, db: Path, column: str, named: bool, caplog: pytest.LogCaptureFixture
    ) -> None:
        """sqlite3 raises for the whole row, so this looked like a store that is down."""
        key, record = create_key("alice@x", ["reader"], actor="test", db_path=db)
        other, _ = create_key("bob@x", ["reader"], actor="test", db_path=db)
        _store(db, record["key_id"], column, b'["reader"]\xff')
        caplog.clear()  # creating a key names it at INFO, which a logger left at that level keeps
        with caplog.at_level("WARNING", logger="novafabric"):
            assert verify_key(key, db_path=db) is None
        assert (record["key_id"] in caplog.text) is named
        assert verify_key(other, db_path=db) is not None

    @pytest.mark.parametrize(
        "column", ["owner", "roles", "workspace", "expires_at", "last_used_at", "rotated_to"]
    )
    def test_a_key_with_a_field_that_is_not_text_is_named_and_can_be_revoked(
        self, db: Path, column: str
    ) -> None:
        from novafabric._stored_record import StoredRecordError
        from novafabric.server.api_keys import key_workspace

        _, record = create_key("alice@x", ["reader"], actor="test", db_path=db)
        key_id = record["key_id"]
        _store(db, key_id, column, b"\xff")
        with pytest.raises(StoredRecordError) as listed:
            list_keys(db_path=db)
        assert listed.value.__notes__ == [f"the record is {key_id!r}"]
        if column != "last_used_at":
            with pytest.raises(StoredRecordError):
                rotate_key(key_id, actor="test", db_path=db)
        workspace = key_workspace(key_id, db_path=db)
        assert workspace is None if column != "workspace" else isinstance(workspace, str)
        revoke_key(key_id, actor="test", db_path=db)
        conn = sqlite3.connect(str(db))
        rows = conn.execute("SELECT key_id, revoked_at IS NOT NULL FROM api_keys").fetchall()
        conn.close()
        assert rows == [(key_id, 1)]

    def test_a_last_use_that_is_not_text_refuses_no_key_and_is_replaced(self, db: Path) -> None:
        key, record = create_key("alice@x", ["reader"], actor="test", db_path=db)
        _store(db, record["key_id"], "last_used_at", b"\xff")
        assert verify_key(key, db_path=db) is not None
        used = list_keys(db_path=db)[0]["last_used_at"]
        assert datetime.fromisoformat(used).tzinfo is not None

    def test_a_time_in_another_zone_still_counts(self, db: Path) -> None:
        key, record = create_key("alice@x", ["reader"], actor="test", db_path=db)
        _store(db, record["key_id"], "expires_at", "2099-01-01T00:00:00+05:00")
        assert verify_key(key, db_path=db) is not None
        _store(db, record["key_id"], "expires_at", "2001-01-01T00:00:00+05:00")
        assert verify_key(key, db_path=db) is None


# ---------------------------------------------------------------------------
# CLI rotate — nova server api-key rotate
# ---------------------------------------------------------------------------


class TestCliRotate:
    def test_rotate_cli_prints_successor_once_with_window(
        self, db: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from novafabric.cli.main import app

        # FLAKE HISTORY — read before "simplifying" this.
        #
        # This test has failed twice in full-suite (~9k, xdist) runs and has
        # never reproduced in isolation, in its own file under -n auto, or in
        # a targeted subset. The root cause is NOT established.
        #
        # Ruled out: mid-token Rich wrapping. At COLUMNS=30 the nvfk_ token
        # still emerges intact, so a narrow terminal is not the mechanism.
        # Ruled out: global COLUMNS mutation by another test — no test sets it
        # outside monkeypatch.
        #
        # 2026-07-20 — RESOLVED, and not here. The cause was never in this
        # file. create_app() leaked a watchdog observer thread per call; the
        # accumulated threads eventually starved an xdist worker of C stack
        # inside pydantic-core's schema generation and SEGFAULTED it, and
        # pytest then blamed whichever test was running. Fixed in
        # serve/app.py; see tests/serve/test_capsule_watcher_no_eager_observer.py.
        #
        # Three hypotheses were wrong before that: mid-token Rich wrapping
        # (disproved at COLUMNS=30), global COLUMNS mutation (no test does
        # it), and the splitlines()[-1] idiom. The extract_one_key() change
        # was a real robustness improvement but did NOT fix this, and was
        # briefly reported as though it had.
        #
        # Kept as a record because the diagnostic lesson generalises: a
        # failure that only appears in the full suite, never in isolation, and
        # names a DIFFERENT test each time is evidence of process-level
        # resource exhaustion, not a bug in the named test. Pinning COLUMNS
        # below is now merely defensive.
        monkeypatch.setenv("COLUMNS", "200")

        _, record = create_key("alice@x", ["reader"], actor="test", db_path=db)
        result = runner.invoke(
            app,
            ["server", "api-key", "rotate", record["key_id"], "--db-path", str(db)],
        )
        assert result.exit_code == 0, result.output
        assert "shown once" in result.output.lower()
        assert "overlap" in result.output.lower()
        assert verify_key(extract_one_key(result.output), db_path=db) is not None

    def test_rotate_cli_unknown_key_fails(self, db: Path) -> None:
        from novafabric.cli.main import app

        result = runner.invoke(
            app, ["server", "api-key", "rotate", "nosuchkey", "--db-path", str(db)]
        )
        assert result.exit_code == 1


# ---------------------------------------------------------------------------
# Auth integration: Bearer nvfk_... resolves via verify_key (RBAC end-to-end)
# ---------------------------------------------------------------------------


def _client(tmp_path: Path) -> TestClient:
    # Default registry (per-test NOVAFABRIC_HOME): the keys below are created there.
    cfg = ServerConfig(local_token=TEST_TOKEN)
    return TestClient(create_app(cfg), raise_server_exceptions=False)


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


class TestAuthIntegration:
    @pytest.mark.parametrize("workspace", ["", "  "])
    def test_a_blank_workspace_is_a_400_and_no_key(self, tmp_path: Path, workspace: str) -> None:
        resp = _client(tmp_path).post(
            "/v0/api-keys",
            json={"owner": "ci-bot", "roles": ["reader"], "workspace": workspace},
            headers=_bearer(TEST_TOKEN),
        )
        assert resp.status_code == 400, resp.text
        assert "workspace name is empty" in resp.json()["error"]["message"]
        assert list_keys() == []

    def test_reader_key_can_hit_reader_route(self, tmp_path: Path) -> None:
        client = _client(tmp_path)
        key, _ = create_key("alice@example.com", ["reader"], actor="test")
        resp = client.get("/v0/assets", headers=_bearer(key))
        assert resp.status_code == 200, resp.text

    def test_reader_key_cannot_hit_writer_route(self, tmp_path: Path) -> None:
        client = _client(tmp_path)
        key, _ = create_key("alice@example.com", ["reader"], actor="test")
        resp = client.post(
            "/v0/assets",
            json={"name": "m", "type": "model", "version": "1.0.0"},
            headers=_bearer(key),
        )
        assert resp.status_code == 403, resp.text

    def test_writer_key_can_hit_writer_route(self, tmp_path: Path) -> None:
        client = _client(tmp_path)
        key, _ = create_key("ci-bot", ["writer"], actor="test")
        resp = client.post(
            "/v0/assets",
            json={"name": "m", "type": "model", "version": "1.0.0"},
            headers=_bearer(key),
        )
        # Past authn (401) and RBAC (403) — the 400 is the route's own
        # body validation (spec_yaml required), which proves writer access.
        assert resp.status_code not in (401, 403), resp.text

    def test_revoked_key_gets_401_immediately(self, tmp_path: Path) -> None:
        client = _client(tmp_path)
        key, record = create_key("alice@example.com", ["reader"], actor="test")
        assert client.get("/v0/assets", headers=_bearer(key)).status_code == 200
        revoke_key(record["key_id"], actor="test")
        assert client.get("/v0/assets", headers=_bearer(key)).status_code == 401

    def test_invalid_nvfk_bearer_is_401_not_fallthrough(self, tmp_path: Path) -> None:
        client = _client(tmp_path)
        resp = client.get("/v0/assets", headers=_bearer("nvfk_deadbeef_" + "x" * 43))
        assert resp.status_code == 401

    def test_non_nvfk_tokens_follow_existing_path(self, tmp_path: Path) -> None:
        client = _client(tmp_path)
        # The ADR-0184 local token still authenticates unchanged.
        resp = client.get("/v0/assets", headers=_bearer(TEST_TOKEN))
        assert resp.status_code == 200


# ---------------------------------------------------------------------------
# Secret-scanner rule (capture/secrets.py)
# ---------------------------------------------------------------------------


class TestScannerRule:
    def test_nvfk_rule_fires_on_seeded_key_in_capsule_text(self, tmp_path: Path, db: Path) -> None:
        from novafabric.capture.secrets import SecretScannerV0

        key, _ = create_key("alice@example.com", ["reader"], actor="test", db_path=db)
        capsule_dir = tmp_path / "capsule"
        capsule_dir.mkdir()
        target = capsule_dir / "model-calls.jsonl"
        target.write_text(json.dumps({"messages": [f"my key is {key}"]}) + "\n")

        proof = SecretScannerV0(capsule_dir, "run-test").scan_and_redact()

        rule_ids = {f["rule_id"] for f in proof["findings"]}
        assert "novafabric-api-key" in rule_ids
        _, secret = parse_key(key)  # type: ignore[misc]
        redacted = target.read_text()
        assert secret not in redacted
        assert "[REDACTED:novafabric-api-key]" in redacted

    def test_redact_secrets_in_text_masks_nvfk(self, db: Path) -> None:
        from novafabric.capture.secrets import redact_secrets_in_text

        key, _ = create_key("alice@example.com", ["reader"], actor="test", db_path=db)
        out = redact_secrets_in_text(f"leak: {key}")
        assert key not in out
        assert "novafabric-api-key" in out


# ---------------------------------------------------------------------------
# CLI smoke — nova server api-key create|list|revoke
# ---------------------------------------------------------------------------

runner = CliRunner()


class TestCli:
    def _create(self, db: Path, *extra: str) -> tuple[str, str]:
        from novafabric.cli.main import app

        result = runner.invoke(
            app,
            [
                "server",
                "api-key",
                "create",
                "--owner",
                "alice@example.com",
                "--roles",
                "reader",
                "--db-path",
                str(db),
                *extra,
            ],
        )
        assert result.exit_code == 0, result.output
        key = extract_one_key(result.output)
        key_id, _ = parse_key(key)  # type: ignore[misc]
        return key, key_id

    @pytest.mark.parametrize("workspace", ["", "  "])
    def test_create_with_a_blank_workspace_is_one_line_and_exit_1(
        self, db: Path, workspace: str
    ) -> None:
        from novafabric.cli.main import app

        result = runner.invoke(
            app,
            ["server", "api-key", "create", "--owner", "a", "--workspace", workspace,
             "--db-path", str(db)],
        )
        assert result.exit_code == 1, result.output
        # Which file, that it is a new one, and then the refusal on one line.
        registry, note, error = result.stderr.splitlines()
        assert registry.startswith("Registry: ")
        assert note.startswith("note: this file does not exist")
        assert error.startswith("the workspace name is empty"), result.stderr
        assert KEY_PREFIX not in result.output
        assert list_keys(db_path=db) == []

    def test_create_prints_key_once_with_warning(self, db: Path) -> None:
        from novafabric.cli.main import app

        result = runner.invoke(
            app,
            [
                "server",
                "api-key",
                "create",
                "--owner",
                "alice@example.com",
                "--roles",
                "reader,auditor",
                "--db-path",
                str(db),
            ],
        )
        assert result.exit_code == 0, result.output
        assert "shown once" in result.output.lower()
        # Exactly one — "shown once" is a claim the test should check, not trust.
        key = extract_one_key(result.output)
        assert verify_key(key, db_path=db) is not None

    def test_create_rejects_bad_role(self, db: Path) -> None:
        from novafabric.cli.main import app

        result = runner.invoke(
            app,
            [
                "server",
                "api-key",
                "create",
                "--owner",
                "alice@example.com",
                "--roles",
                "superuser",
                "--db-path",
                str(db),
            ],
        )
        assert result.exit_code != 0

    def test_list_shows_key_id_but_no_secret(self, db: Path) -> None:
        from novafabric.cli.main import app

        key, key_id = self._create(db)
        _, secret = parse_key(key)  # type: ignore[misc]
        result = runner.invoke(app, ["server", "api-key", "list", "--db-path", str(db)])
        assert result.exit_code == 0, result.output
        assert key_id in result.output
        assert secret not in result.output

    @pytest.mark.parametrize(
        ("workspace", "shown"), [("", '""'), ("  ", '"  "'), (None, "—"), ("ml", "ml")]
    )
    def test_list_tells_a_blank_workspace_from_none(
        self, db: Path, workspace: str | None, shown: str
    ) -> None:
        """An older release could store a blank name; its key must be findable."""
        import sqlite3

        from novafabric.cli.main import app

        _, key_id = self._create(db)
        with sqlite3.connect(db) as conn:
            conn.execute("UPDATE api_keys SET workspace = ?", (workspace,))
        result = runner.invoke(app, ["server", "api-key", "list", "--db-path", str(db)])
        assert result.exit_code == 0, result.output
        (row,) = [line for line in result.output.splitlines() if key_id in line]
        assert row.split("│")[4][1:].rstrip() == shown

    def test_revoke_by_key_id(self, db: Path) -> None:
        from novafabric.cli.main import app

        key, key_id = self._create(db)
        result = runner.invoke(app, ["server", "api-key", "revoke", key_id, "--db-path", str(db)])
        assert result.exit_code == 0, result.output
        assert verify_key(key, db_path=db) is None

    def test_revoke_unknown_key_id_fails(self, db: Path) -> None:
        from novafabric.cli.main import app

        result = runner.invoke(
            app, ["server", "api-key", "revoke", "nosuchkey", "--db-path", str(db)]
        )
        assert result.exit_code == 1

    def test_list_empty_store(self, db: Path) -> None:
        from novafabric.cli.main import app

        db.touch()  # an empty store that is there
        result = runner.invoke(app, ["server", "api-key", "list", "--db-path", str(db)])
        assert result.exit_code == 0, result.output
        assert "no api keys" in result.output.lower()


class TestKeyIdIsCliSafe:
    """A key_id must be usable as a positional CLI argument.

    `secrets.token_urlsafe` draws from `A-Za-z0-9-_`, so 1 in 65 ids began with
    a hyphen and Click parsed it as an option ("No such option: -J") — making
    ~1.5% of issued keys impossible to rotate or revoke from the CLI. It also
    produced a rare, repeatedly-misattributed flake in this file.
    """

    def test_generated_key_ids_never_start_with_a_hyphen(self) -> None:
        from novafabric.server.api_keys import _generate_key_id

        # 5,000 draws: at the natural 1.54% rate, seeing zero leading hyphens
        # by chance would be about (1 - 0.0154) ** 5000, i.e. ~1e-34.
        ids = [_generate_key_id() for _ in range(5000)]
        offenders = [k for k in ids if not k[:1].isalnum()]
        assert not offenders, f"key_ids unusable as CLI arguments: {offenders[:5]}"

    def test_generated_key_ids_keep_their_shape(self) -> None:
        """Only position 0 is constrained — length and alphabet are unchanged."""
        import string

        from novafabric.server.api_keys import _KEY_ID_LEN, _generate_key_id

        urlsafe = set(string.ascii_letters + string.digits + "-_")
        ids = [_generate_key_id() for _ in range(200)]
        assert {len(k) for k in ids} == {_KEY_ID_LEN}
        # The rest of the id may still contain - and _ ; that is fine, only
        # position 0 is what Click cares about.
        assert all(set(k) <= urlsafe for k in ids)

    def test_a_leading_hyphen_id_is_what_broke_the_cli(self, db: Path) -> None:
        """Pins the mechanism, so the guard above cannot be 'simplified' away
        by someone who no longer remembers why it exists."""
        from novafabric.cli.main import app

        result = runner.invoke(
            app, ["server", "api-key", "rotate", "-Jabc123", "--db-path", str(db)]
        )
        assert result.exit_code == 2
        assert "No such option" in result.output

    def test_legacy_hyphen_ids_remain_reachable_via_the_separator(self, db: Path) -> None:
        """Keys issued before the fix must not become unmanageable."""
        import sqlite3

        from novafabric.cli.main import app

        _, record = create_key("alice@x", ["reader"], actor="test", db_path=db)
        with sqlite3.connect(db) as conn:
            conn.execute("UPDATE api_keys SET key_id = ?", ("-Jabc123",))
        result = runner.invoke(
            app,
            ["server", "api-key", "rotate", "--db-path", str(db), "--", "-Jabc123"],
        )
        assert result.exit_code == 0, result.output
        assert "rotated" in result.output
        assert record["key_id"]  # the fixture key existed before we renamed it
