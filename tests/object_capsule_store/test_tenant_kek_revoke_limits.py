"""Revoking a tenant deletes its key, so it follows legal holds and leaves an audit entry."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from novafabric.audit import AuditLog
from novafabric.trust.tenant_keys import (
    REVOKED_TENANTS_FILE,
    is_tenant_revoked,
    revoke_tenant_kek,
)


@pytest.fixture
def log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "log" / "audit.jsonl"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nf"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(path))
    monkeypatch.chdir(tmp_path)
    return path


@pytest.fixture
def keks(tmp_path: Path, log: Path) -> Path:
    directory = tmp_path / "keks"
    directory.mkdir()
    (directory / "acme.kek").write_bytes(b"k" * 32)
    return directory


def _hold(tmp_path: Path, state: str) -> None:
    from novafabric.retention.holds import place_hold

    if state == "active":
        place_hold("other", "case 1", actor="t")
        return
    ledger = tmp_path / "nf" / "registries" / "r" / "holds.jsonl"
    ledger.parent.mkdir(parents=True)
    ledger.write_text("{broken\n")


@pytest.mark.parametrize("state", ["active", "damaged"])
def test_a_hold_keeps_the_key(tmp_path: Path, keks: Path, log: Path, state: str) -> None:
    from novafabric.trust.tenant_keys import TenantKeyHeldError

    _hold(tmp_path, state)
    with pytest.raises(TenantKeyHeldError, match="acme"):
        revoke_tenant_kek(keks, "acme")
    assert (keks / "acme.kek").read_bytes() == b"k" * 32
    assert not (keks / REVOKED_TENANTS_FILE).exists()


def test_a_tenant_without_a_key_can_be_revoked_under_a_hold(tmp_path: Path, keks: Path) -> None:
    _hold(tmp_path, "active")
    assert revoke_tenant_kek(keks, "newco") is False
    assert is_tenant_revoked(keks, "newco")


def test_one_entry_says_which_key_was_deleted(keks: Path, log: Path) -> None:
    assert revoke_tenant_kek(keks, "acme", actor="alice") is True
    assert revoke_tenant_kek(keks, "acme", actor="alice") is False  # nothing left to do
    [entry] = [json.loads(line) for line in log.read_text().splitlines()]
    assert (entry["event_type"], entry["actor"], entry["resource_id"]) == (
        "tenant_key.revoke", "alice", "acme",
    )
    assert entry["details"] == {"kek_dir": str(keks), "deletes_key_file": True}
    assert AuditLog(log).verify() == []


def test_the_key_stays_when_the_log_cannot_take_the_entry(
    keks: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _full(self: AuditLog, **_kwargs: object) -> None:
        raise OSError("disk full")

    with monkeypatch.context() as patched:
        patched.setattr(AuditLog, "append", _full)
        with pytest.raises(OSError, match="disk full"):
            revoke_tenant_kek(keks, "acme")
    assert (keks / "acme.kek").exists()
    assert revoke_tenant_kek(keks, "acme") is True  # called again, it finishes
