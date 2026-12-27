"""The protected-label policy gate reads the file that was meant, and is audited.

A relative ``policy_ref`` was stored as typed and read from the approver's own
directory, so two checkers could gate on two different files. An empty one (an
unset shell variable) was accepted and then allowed with the built-in default.
Neither an allow nor a deny reached the audit log.
"""
from __future__ import annotations

import base64
import sqlite3
from pathlib import Path
from typing import Any

import pytest
import yaml
from cryptography.hazmat.primitives import serialization
from typer.testing import CliRunner

from novafabric.audit import AuditEventType, AuditLog, resolve_audit_log_path
from novafabric.cli.main import app
from novafabric.policy import PolicyDecision, PolicyInput
from novafabric.registry import protected_labels as pl
from novafabric.registry.labels import get_label, set_label
from novafabric.registry.prompts import register_prompt_version
from novafabric.trust import keyring as kr


@pytest.fixture(autouse=True)
def _signers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(kr, "_KEYRING_DIR", tmp_path / "keyring")
    rows = []
    for identity in ("alice", "bob"):
        key, _ = kr.ensure_keypair(identity, create=True)
        raw = key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
        rows.append(
            {
                "identity": identity,
                "public_key": base64.b64encode(raw).decode(),
                "roles": ["proposer", "approver"],
            }
        )
    trust = tmp_path / "promote-signers.yaml"
    trust.write_text(yaml.safe_dump({"signers": rows}), encoding="utf-8")
    monkeypatch.setenv("NOVAFABRIC_PROMOTE_SIGNERS", str(trust))


@pytest.fixture()
def db(tmp_path: Path) -> Path:
    path = tmp_path / "registry.db"
    register_prompt_version(prompt_id="triage", template="v1", db_path=path)
    register_prompt_version(prompt_id="triage", template="v2", db_path=path)
    set_label("triage", "production", "1", db_path=path)
    return path


class _Engine:
    def __init__(self, allow: bool) -> None:
        self.allow = allow

    def evaluate(self, input_: PolicyInput) -> PolicyDecision:
        return PolicyDecision(allow=self.allow, reason="engine says so", decision_id="dec-1")


def _engine(monkeypatch: pytest.MonkeyPatch, allow: bool) -> None:
    monkeypatch.setattr("novafabric.policy.get_policy_engine", lambda: _Engine(allow))


def _protect(db: Path, **kwargs: Any) -> dict[str, Any]:
    return pl.protect_label("triage", "production", db_path=db, **kwargs)


def _propose_and_approve(db: Path) -> tuple[dict[str, Any], str]:
    move = pl.propose_move("triage", "production", "2", identity="alice", db_path=db)
    return pl.approve_move(
        "triage", "production", move["move_id"], identity="bob", db_path=db
    )


def _target(db: Path) -> str:
    return str(get_label("triage", "production", db_path=db)["target_version"])


def _store_policy_ref(db: Path, policy_ref: str) -> None:
    """A protection row as an earlier version wrote it (the table is append-only)."""
    _protect(db)
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO asset_label_protection SELECT 'legacy', schema_version, asset_name, "
        "label, protected, required_approvals, ?, note, created_by, "
        "'9999-01-01T00:00:00+00:00' FROM asset_label_protection LIMIT 1",
        (policy_ref,),
    )
    conn.commit()
    conn.close()


def _policy_entries() -> list[Any]:
    return [
        e
        for e in AuditLog(resolve_audit_log_path()).query()
        if e.details.get("action") == "label.protected_move"
    ]


# ── the path that is stored and read ──────────────────────────────────────────


def test_a_relative_policy_ref_is_stored_as_absolute(
    db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    maker, checker = tmp_path / "maker", tmp_path / "checker"
    maker.mkdir()
    checker.mkdir()
    (maker / "p.rego").write_text("package novafabric.authz\n# meant\n", encoding="utf-8")
    (checker / "p.rego").write_text("package novafabric.authz\n# other\n", encoding="utf-8")
    monkeypatch.chdir(maker)
    record = _protect(db, policy_ref="p.rego")
    assert record["policy_ref"] == str(maker / "p.rego")

    read: list[Path] = []
    real = pl._read_policy_source

    def spy(path: Path) -> str:
        read.append(path)
        return real(path)

    monkeypatch.setattr(pl, "_read_policy_source", spy)
    _engine(monkeypatch, allow=True)
    monkeypatch.chdir(checker)
    assert _propose_and_approve(db)[1] == "applied"
    assert read == [maker / "p.rego"]


def test_naming_the_same_file_again_is_not_a_relaxation(
    db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    _protect(db, policy_ref=str(tmp_path / "p.rego"))
    assert _protect(db, policy_ref="./p.rego")["policy_ref"] == str(tmp_path / "p.rego")


def test_the_same_relative_name_elsewhere_is_a_relaxation(
    db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.chdir(tmp_path)
    _protect(db, policy_ref="p.rego")
    monkeypatch.chdir(other)
    with pytest.raises(pl.ProtectionRelaxationRequiresApprovalError):
        _protect(db, policy_ref="p.rego")


def test_a_parent_step_is_kept_for_the_filesystem(
    db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    assert _protect(db, policy_ref="link/../p.rego")["policy_ref"] == str(
        tmp_path / "link" / ".." / "p.rego"
    )


@pytest.mark.parametrize("stored", ["p.rego", "../p.rego", "", "  "])
def test_a_stored_relative_or_blank_policy_ref_fails_closed(
    db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stored: str
) -> None:
    (tmp_path / "p.rego").write_text("package novafabric.authz\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    _engine(monkeypatch, allow=True)
    _store_policy_ref(db, stored)
    assert pl.get_protection("triage", "production", db_path=db) is not None
    record, detail = _propose_and_approve(db)
    assert record["state"] == "pending"
    assert record["policy_ref"] == stored
    assert "fail-closed" in detail
    assert _target(db) == "1"


@pytest.mark.parametrize("stored", ["", "p.rego"])
def test_one_person_cannot_drop_a_stored_unusable_policy_ref(db: Path, stored: str) -> None:
    _store_policy_ref(db, stored)
    with pytest.raises(pl.ProtectionRelaxationRequiresApprovalError):
        _protect(db)


# ── an empty value ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("blank", ["", "   ", "\n"])
def test_a_blank_policy_ref_is_refused_and_nothing_is_stored(db: Path, blank: str) -> None:
    with pytest.raises(ValueError, match="empty or blank"):
        _protect(db, policy_ref=blank)
    assert pl.get_protection("triage", "production", db_path=db) is None


def test_a_blank_policy_ref_is_refused_for_a_protection_change(db: Path) -> None:
    _protect(db, required_approvals=2)
    with pytest.raises(ValueError, match="empty or blank"):
        pl.propose_protection_change(
            "triage", "production", policy_ref="", identity="alice", db_path=db
        )
    assert pl.list_protection_changes("triage", db_path=db) == []


def test_the_command_refuses_an_empty_policy_ref() -> None:
    result = CliRunner().invoke(
        app, ["label", "protect", "prompt:triage", "production", "--policy-ref", ""]
    )
    assert result.exit_code == 1
    assert "empty or blank" in " ".join(result.output.split())


# ── the audit log ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("allow", "event"),
    [(True, AuditEventType.POLICY_ALLOW), (False, AuditEventType.POLICY_DENY)],
)
def test_a_decision_is_audited_and_can_be_explained(
    db: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    allow: bool,
    event: AuditEventType,
) -> None:
    rego = tmp_path / "p.rego"
    rego.write_text("package novafabric.authz\n", encoding="utf-8")
    _engine(monkeypatch, allow)
    _protect(db, policy_ref=str(rego))
    record, detail = _propose_and_approve(db)

    (entry,) = _policy_entries()
    assert (entry.event_type, entry.actor, entry.resource_id) == (event, "bob", "triage@2")
    assert entry.details["decision_id"] == "dec-1"
    assert entry.details["move_id"] == record["move_id"]
    assert entry.details["label"] == "production"
    assert ("decision_id=dec-1" in detail) is not allow
    result = CliRunner().invoke(app, ["policy", "explain", "dec-1"])
    assert result.exit_code == 0, result.output


def test_the_built_in_default_allow_is_audited(db: Path) -> None:
    _protect(db)
    assert _propose_and_approve(db)[1] == "applied"
    (entry,) = _policy_entries()
    assert entry.event_type == AuditEventType.POLICY_ALLOW
    assert entry.details["decision_id"]


def test_an_unreadable_policy_is_audited_as_a_deny(db: Path, tmp_path: Path) -> None:
    _protect(db, policy_ref=str(tmp_path / "missing.rego"))
    _, detail = _propose_and_approve(db)
    (entry,) = _policy_entries()
    assert entry.event_type == AuditEventType.POLICY_DENY
    assert entry.details["decision_id"] in detail


def test_nothing_is_applied_when_the_decision_cannot_be_recorded(
    db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _protect(db)
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path))  # a directory
    move = pl.propose_move("triage", "production", "2", identity="alice", db_path=db)
    with pytest.raises(pl.PolicyAuditUnavailableError):
        pl.approve_move(
            "triage", "production", move["move_id"], identity="bob", db_path=db
        )
    stored = pl.get_move("triage", move["move_id"], db_path=db)
    assert (stored["state"], stored["approvals"]) == ("pending", [])
    assert _target(db) == "1"
