"""Promotion and registry state that read as more favourable than it was."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from novafabric.eval import runner
from novafabric.promote.bundle_store import PromoteBundleStore
from novafabric.promote.policy_store import PolicyStore
from novafabric.promote.predicates import (
    APPROVAL_PAYLOAD_TYPE,
    BYPASS_PAYLOAD_TYPE,
    PROPOSAL_PAYLOAD_TYPE,
    PromoteTrust,
    build_approval_predicate,
    build_bypass_predicate,
    build_policy_predicate,
    build_proposal_predicate,
    sign_promote_envelope,
    stored_bypass_limit_hours,
)
from novafabric.promote.verifier import verify_sod
from novafabric.registry import labels, protected_labels, service
from novafabric.registry.store import get_connection, record_status_change, spec_digest
from novafabric.spec.models import AssetStatus
from novafabric.spec.validator import validate_spec
from novafabric.trust import keyring

PAST = "2020-01-01T00:00:00+00:00"
CAPSULE = "cap-hunt"
SELF_SIGNED = PromoteTrust((), insecure_self_signed=True)


def _write_key(path: Path) -> ec.EllipticCurvePrivateKey:
    key = ec.generate_private_key(ec.SECP256R1())
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return key


def _write_cert(path: Path, key: ec.EllipticCurvePrivateKey, name: str) -> None:
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))


def _signed_pair(
    tmp_path: Path, *, same_key: bool, decision: str = "approved", digest: str = "a" * 64
) -> PromoteBundleStore:
    """A proposal by ``alice`` and a decision by ``alice-2``, stored for CAPSULE."""
    maker = _write_key(tmp_path / "maker.pem")
    checker = maker if same_key else ec.generate_private_key(ec.SECP256R1())
    (tmp_path / "checker.pem").write_bytes(
        checker.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    _write_cert(tmp_path / "maker.crt", maker, "alice")
    _write_cert(tmp_path / "checker.crt", checker, "alice-2")
    store = PromoteBundleStore(tmp_path)
    proposal = sign_promote_envelope(
        json.dumps(
            build_proposal_predicate(
                CAPSULE, digest, "staging", "a justification long enough", "alice", "1"
            )
        ).encode(),
        PROPOSAL_PAYLOAD_TYPE,
        tmp_path / "maker.pem",
        tmp_path / "maker.crt",
    )
    approval = sign_promote_envelope(
        json.dumps(build_approval_predicate(proposal, decision, "alice-2")).encode(),
        APPROVAL_PAYLOAD_TYPE,
        tmp_path / "checker.pem",
        tmp_path / "checker.crt",
    )
    store.put_approval(CAPSULE, approval, store.put_proposal(CAPSULE, proposal))
    return store


@pytest.mark.parametrize(("same_key", "exit_code"), [(True, 6), (False, 0)])
def test_one_key_under_two_names_cannot_approve_itself(
    tmp_path: Path, same_key: bool, exit_code: int
) -> None:
    store = _signed_pair(tmp_path, same_key=same_key)
    policies = PolicyStore(tmp_path / "policy.db")
    policies.put(json.dumps(build_policy_predicate(["alice"], ["alice-2"])))

    result = verify_sod(CAPSULE, policies, store, trust=SELF_SIGNED)

    assert (result.exit_code, result.passed) == (exit_code, exit_code == 0)


@pytest.mark.parametrize(("decision", "approved"), [("rejected", False), ("approved", True)])
def test_a_signed_rejection_is_not_listed_as_an_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, decision: str, approved: bool
) -> None:
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app as create_serve_app
    from novafabric.server.routes import seal

    monkeypatch.setenv("NOVAFABRIC_PROMOTE_INSECURE_SELF_SIGNED", "1")
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.log"))
    _signed_pair(tmp_path, same_key=False, decision=decision)

    [listed] = asyncio.run(seal.list_seal_proposals(CAPSULE))
    app = create_serve_app(
        capsule_dir=tmp_path / "capsules", db_path=tmp_path / "reg.db", token="t" * 32
    )
    [shown] = TestClient(app).get(
        f"/api/seal/{CAPSULE}/proposals", headers={"host": "localhost", "Authorization": "Bearer " + "t" * 32}
    ).json()

    who = "alice-2" if approved else None
    assert (listed.has_approval, listed.approver_subject) == (approved, who)
    assert (shown["has_approval"], shown["approver_subject"]) == (approved, who)


def _register(tmp_path: Path, db: Path, version: str, *, asset_type: str = "tool") -> None:
    body = "entrypoint: /x"
    if asset_type == "agent":
        body = (
            "model: {provider: p, name: m}\n  tools: []\n  prompts: {}\n"
            "  policies: []\n  evals: [suite]"
        )
    path = tmp_path / f"{version}.yaml"
    path.write_text(
        f'novafabric_spec_version: "1"\nasset_type: {asset_type}\nname: t\n'
        f"version: {version}\nspec:\n  {body}\n"
    )
    service.register_asset(validate_spec(path), path, db_path=db)


@pytest.fixture
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.log"))
    return tmp_path / "reg.db"


def test_a_second_rollback_does_not_restore_the_withdrawn_version(
    tmp_path: Path, db: Path
) -> None:
    for version in ("1.0.0", "2.0.0", "3.0.0"):
        _register(tmp_path, db, version)
        service.promote_asset("t", version, AssetStatus.production, "ci", db_path=db)

    restored = [
        service.rollback_asset("t", None, actor="sre", db_path=db)["restored_version"]
        for _ in range(2)
    ]
    assert restored == ["2.0.0", "1.0.0"]

    with pytest.raises(service.RollbackError, match="earlier rollback withdrew"):
        service.rollback_asset("t", None, actor="sre", db_path=db)
    assert service.get_asset("t", "1.0.0", db_path=db)["status"] == "production"

    # Naming the version still undoes a rollback, and makes it eligible again.
    named = service.rollback_asset("t", "3.0.0", actor="sre", db_path=db)
    assert named["restored_version"] == "3.0.0"


@contextmanager
def _clock_stepped_back() -> Iterator[None]:
    with (
        patch.object(labels, "_now", return_value=PAST),
        patch.object(protected_labels, "_now", return_value=PAST),
    ):
        yield


def test_label_moves_and_protection_hold_when_the_clock_steps_back(
    tmp_path: Path, db: Path
) -> None:
    _register(tmp_path, db, "1.0.0")
    _register(tmp_path, db, "2.0.0")
    labels.set_label("t", "prod", "1.0.0", db_path=db)
    protected_labels.protect_label("t", "prod", protected=False, db_path=db)

    with _clock_stepped_back():
        labels.set_label("t", "prod", "2.0.0", db_path=db)
        config = protected_labels.protect_label("t", "prod", db_path=db)

    assert labels.get_label("t", "prod", db_path=db)["target_version"] == "2.0.0"
    assert config["protected"] is True
    with pytest.raises(labels.ProtectedLabelError):
        labels.set_label("t", "prod", "1.0.0", db_path=db)


def test_approved_changes_take_effect_when_the_clock_steps_back(
    tmp_path: Path, db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(keyring, "_KEYRING_DIR", tmp_path / "keyring")
    signers = []
    for who, role in (("alice", "proposer"), ("bob", "approver")):
        key, _ = keyring.ensure_keypair(who, create=True)
        raw = key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
        signers.append(
            {"identity": who, "public_key": base64.b64encode(raw).decode(), "roles": [role]}
        )
    trust = tmp_path / "promote-signers.yaml"
    trust.write_text(json.dumps({"signers": signers}))
    monkeypatch.setenv("NOVAFABRIC_PROMOTE_SIGNERS", str(trust))
    _register(tmp_path, db, "1.0.0")
    _register(tmp_path, db, "2.0.0")
    labels.set_label("t", "prod", "1.0.0", db_path=db)
    protected_labels.protect_label("t", "prod", db_path=db)

    with _clock_stepped_back():
        move = protected_labels.propose_move("t", "prod", "2.0.0", identity="alice", db_path=db)
        _, moved = protected_labels.approve_move(
            "t", "prod", move["move_id"], identity="bob", db_path=db
        )
        change = protected_labels.propose_protection_change(
            "t", "prod", protected=False, identity="alice", db_path=db
        )
        applied, _ = protected_labels.approve_protection_change(
            "t", "prod", change["change_id"], identity="bob", db_path=db
        )

    assert (moved, applied["state"]) == ("applied", "applied")
    assert labels.get_label("t", "prod", db_path=db)["target_version"] == "2.0.0"
    config = protected_labels.get_protection("t", "prod", db_path=db)
    assert config is not None and config["protected"] is False


def test_a_newer_eval_failure_blocks_when_the_clock_steps_back(
    tmp_path: Path, db: Path
) -> None:
    _register(tmp_path, db, "1.0.0", asset_type="agent")

    def evaluate(passed: bool) -> None:
        suite = MagicMock()
        suite.name = "suite"
        suite.load.return_value = lambda spec: {"passed": passed}
        with patch.object(runner, "entry_points", return_value=[suite]):
            runner.run_evals("t", "1.0.0", db_path=db)

    evaluate(True)
    with patch.object(runner, "_now", return_value=PAST):
        evaluate(False)

    with pytest.raises(service.PromotionBlockedError, match="most recent evaluation"):
        service.promote_asset("t", "1.0.0", AssetStatus.staging, "ci", db_path=db)
    conn = get_connection(db)
    try:
        assert conn.execute("SELECT COUNT(*) FROM eval_results").fetchone()[0] == 2
    finally:
        conn.close()


def _policies(tmp_path: Path, **changes: object) -> PolicyStore:
    policies = PolicyStore(tmp_path / "policy.db")
    policies.put(json.dumps({**build_policy_predicate(["alice"], ["alice-2"]), **changes}))
    return policies


def test_a_proposal_signed_for_another_capsule_does_not_verify(tmp_path: Path) -> None:
    store = _signed_pair(tmp_path, same_key=False)
    (tmp_path / "promote" / CAPSULE).rename(tmp_path / "promote" / "cap-other")
    policies = _policies(tmp_path)

    # No capsule_dir: the signed capsule id is all that names the capsule.
    moved = verify_sod("cap-other", policies, store, trust=SELF_SIGNED)

    assert (moved.passed, moved.exit_code) == (False, 10)
    assert CAPSULE in moved.message


@pytest.mark.parametrize(
    ("limit", "honoured"),
    [(float("nan"), False), (float("inf"), False), (1e300, False), (10**400, False), (24, True)],
)
def test_an_unusable_bypass_limit_honours_no_bypass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: float, honoured: bool
) -> None:
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.log"))
    store = _signed_pair(tmp_path, same_key=False, decision="rejected")
    until = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    bypass = build_bypass_predicate(
        CAPSULE, "a" * 64, "production", "r" * 50, "alice-2", until, []
    )
    envelope = sign_promote_envelope(
        json.dumps(bypass).encode(),
        BYPASS_PAYLOAD_TYPE,
        tmp_path / "checker.pem",
        tmp_path / "checker.crt",
    )
    store.put_bypass(CAPSULE, envelope, until)
    policies = _policies(tmp_path, bypass_valid_duration_hours=limit)

    result = verify_sod(CAPSULE, policies, store, trust=SELF_SIGNED)

    assert (result.bypass_used, result.passed) == (honoured, honoured)
    assert stored_bypass_limit_hours(policies.get_latest()) == (limit if honoured else None)


def test_refused_approve_and_unregister_calls_are_audited(tmp_path: Path, db: Path) -> None:
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app as create_serve_app

    _register(tmp_path, db, "1.0.0")
    service.promote_asset("t", "1.0.0", AssetStatus.staging, "ci", db_path=db)
    asset_id = service.get_asset("t", "1.0.0", db_path=db)["id"]
    client = TestClient(
        create_serve_app(capsule_dir=tmp_path / "capsules", db_path=db, token="t" * 32),
        headers={"host": "localhost", "Authorization": "Bearer " + "t" * 32},
    )
    body = {"actor": "sre", "role": "owner", "confirmed": True}

    codes = [
        client.post(f"/api/assets/{asset_id}/approve", json=body).status_code,
        client.post("/api/assets/no-such-id/approve", json=body).status_code,
        client.delete("/api/assets/t/1.0.0").status_code,
        client.delete("/api/assets/t/9.9.9").status_code,
    ]
    refused = [e for e in client.get("/api/audit").json()["entries"] if e["result"] == "error"]

    assert codes == [409, 404, 409, 404]
    assert sorted(e["action"] for e in refused) == (
        ["approve_asset"] * 2 + ["unregister_asset"] * 2
    )
    assert all(e["error"] for e in refused)


def _audit_events(tmp_path: Path) -> list[dict[str, Any]]:
    lines = (tmp_path / "audit.log").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines]


def test_an_eval_refusal_is_recorded_after_the_policy_allow(tmp_path: Path, db: Path) -> None:
    _register(tmp_path, db, "1.0.0", asset_type="agent")

    with pytest.raises(service.PromotionBlockedError, match="no passing evaluation"):
        service.promote_asset("t", "1.0.0", AssetStatus.staging, "ci", db_path=db)

    refused = _audit_events(tmp_path)[-1]
    assert refused["event_type"] == "promote.refused"
    assert (refused["actor"], refused["resource_id"]) == ("ci", "t@1.0.0")
    assert (refused["details"]["gate"], refused["details"]["to_status"]) == ("eval", "staging")
    assert "no passing evaluation" in refused["details"]["reason"]

    service.promote_asset("t", "1.0.0", AssetStatus.staging, "ci", force=True, db_path=db)
    events = [e["event_type"] for e in _audit_events(tmp_path)]
    assert events == ["policy.allow", "promote.refused", "policy.allow"]


@pytest.mark.parametrize("target", [None, "1.0.0"])
def test_a_version_promoted_during_a_rollback_is_not_left_in_production(
    tmp_path: Path, db: Path, target: str | None
) -> None:
    for version in ("1.0.0", "2.0.0", "3.0.0"):
        _register(tmp_path, db, version)
    for version in ("1.0.0", "2.0.0"):
        service.promote_asset("t", version, AssetStatus.production, "ci", db_path=db)
    real = service._now
    promoted: list[str] = []

    def promote_first() -> str:
        # Runs after the rollback chose its versions and before it takes the lock.
        if not promoted:
            promoted.append("3.0.0")
            service.promote_asset("t", "3.0.0", AssetStatus.production, "ci", db_path=db)
        return real()

    with (
        patch.object(service, "_now", side_effect=promote_first),
        pytest.raises(service.RollbackError, match="nothing was written"),
    ):
        service.rollback_asset("t", target, actor="sre", db_path=db)
    assert service.get_asset("t", "2.0.0", db_path=db)["status"] == "production"

    done = service.rollback_asset("t", target, actor="sre", db_path=db)
    assert done["archived_version"] == "3.0.0"


def test_verify_names_the_environment_that_was_approved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient
    from typer.testing import CliRunner

    from novafabric.cli.seal_propose import seal_app
    from novafabric.serve.app import create_app as create_serve_app
    from novafabric.server.routes import seal

    monkeypatch.setenv("NOVAFABRIC_PROMOTE_INSECURE_SELF_SIGNED", "1")
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path))
    monkeypatch.setenv("NOVAFABRIC_SEAL_DB_PATH", str(tmp_path / "policy.db"))
    capsule = tmp_path / "capsules" / CAPSULE
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(f"run_id: {CAPSULE}\n")
    digest = hashlib.sha256((capsule / "capsule.yaml").read_bytes()).hexdigest()
    store = _signed_pair(tmp_path, same_key=False, digest=digest)
    policies = _policies(tmp_path)

    result = verify_sod(CAPSULE, policies, store, trust=SELF_SIGNED)
    policies.close()
    assert (result.passed, result.target_environment) == (True, "staging")

    answer = asyncio.run(seal.verify_seal_chain(CAPSULE, capsule_dir=capsule.parent))
    assert (answer.passed, answer.target_environment) == (True, "staging")
    app = create_serve_app(
        capsule_dir=capsule.parent, db_path=tmp_path / "reg.db", token="t" * 32
    )
    shown = TestClient(app).post(
        f"/api/seal/{CAPSULE}/verify",
        headers={"host": "localhost", "Authorization": "Bearer " + "t" * 32},
    ).json()
    assert (shown["passed"], shown["target_environment"]) == (True, "staging")

    printed = CliRunner().invoke(seal_app, ["verify", str(capsule)])
    assert printed.exit_code == 0, printed.output
    assert "signed for environment: staging" in printed.output


@pytest.mark.parametrize(
    ("stored", "decision"),
    [
        ("approved", "approved"),
        ("rejected", "rejected"),
        ("damaged", "unreadable"),
        ("not signed", "unreadable"),
        ("missing", None),
    ],
)
def test_the_proposal_lists_say_what_was_decided(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stored: str, decision: str | None
) -> None:
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app as create_serve_app
    from novafabric.server.routes import seal

    monkeypatch.setenv("NOVAFABRIC_PROMOTE_INSECURE_SELF_SIGNED", "1")
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path))
    signed = "rejected" if stored == "rejected" else "approved"
    _signed_pair(tmp_path, same_key=False, decision=signed)
    [approval] = (tmp_path / "promote" / CAPSULE / "approval").glob("*.json")
    if stored == "damaged":
        approval.write_text("{")
    elif stored == "not signed":
        approval.write_text(json.dumps({"envelope": "{}"}))
    elif stored == "missing":
        approval.unlink()

    [listed] = asyncio.run(seal.list_seal_proposals(CAPSULE))
    app = create_serve_app(
        capsule_dir=tmp_path / "capsules", db_path=tmp_path / "reg.db", token="t" * 32
    )
    [shown] = TestClient(app).get(
        f"/api/seal/{CAPSULE}/proposals",
        headers={"host": "localhost", "Authorization": "Bearer " + "t" * 32},
    ).json()

    assert (listed.decision, shown["decision"]) == (decision, decision)
    assert listed.has_approval is shown["has_approval"] is (decision == "approved")


def test_a_label_on_an_archived_version_says_so(
    tmp_path: Path, db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner

    from novafabric.cli.label import label_app

    monkeypatch.setenv("NOVAFABRIC_DB_PATH", str(db))
    for version in ("1.0.0", "2.0.0"):
        _register(tmp_path, db, version)
    labels.set_label("t", "prod", "2.0.0", db_path=db)
    labels.set_label("t", "old", "1.0.0", db_path=db)
    service.promote_asset("t", "2.0.0", AssetStatus.archived, "ci", db_path=db)

    shown = {r["label"]: r["target_status"] for r in labels.list_labels("t", db_path=db)}
    assert shown == {"latest": "archived", "prod": "archived", "old": "development"}
    assert labels.get_label("t", "latest", db_path=db)["target_status"] == "archived"
    note = service.latest_selector_note("t", "latest", "2.0.0", db_path=db)
    assert note is not None and "archived" in note
    assert service.latest_selector_note("t", "2.0.0", "2.0.0", db_path=db) is None

    def cli(*args: str) -> str:
        result = CliRunner().invoke(label_app, list(args))
        assert result.exit_code == 0, result.output
        return result.output

    assert "archived" in cli("get", "t", "prod")
    assert "archived" not in cli("get", "t", "old")
    assert cli("list", "t").count("archived") == 2
    assert cli("status", "t").count("archived") == 2
    assert "archived" in cli("set", "t", "prod", "2.0.0")
    assert "archived" in cli("set", "t", "canary", "2.0.0")


def _steps(tmp_path: Path, db: Path, steps: str) -> list[str]:
    """Run ``+N`` (register and promote N.0.0), ``xN`` (archive N.0.0), ``<`` (rollback),
    ``<N`` (``--to N.0.0``)."""
    restored = []
    for step in steps.split():
        version = f"{step[1:]}.0.0" if step[1:] else None
        if step[0] == "+":
            assert version is not None
            _register(tmp_path, db, version)
            service.promote_asset("t", version, AssetStatus.production, "ci", db_path=db)
        elif step[0] == "x":
            assert version is not None
            service.promote_asset("t", version, AssetStatus.archived, "ci", db_path=db)
        else:
            done = service.rollback_asset("t", version, actor="sre", db_path=db)
            restored.append(done["restored_version"][0])
    return restored


@pytest.mark.parametrize(
    ("steps", "restored"),
    [
        ("+1 +2 +3 < <3 <", "232"),  # the reported case: 2 was good all along
        ("+1 +2 +3 < <3 < <", "2321"),  # rolled back again: 3 is withdrawn again
        ("+1 +2 +3 < <3 <2 <", "2321"),  # an undo of the undo withdraws 3 again
        ("+1 +2 +3 < <3 <2 <3 <", "23232"),
        ("+1 +2 +3 < <", "21"),  # twice in a row
        ("+1 +2 +3 < < <2 <", "2121"),  # undo of the second only: 3 stays withdrawn
        ("+1 +2 +3 < < <3 <", "2131"),  # undo of both: 2 stays withdrawn by the second
        ("+1 +2 +3 < +4 <", "22"),
        ("+1 +2 +3 < <3 +4 < <", "2332"),
        # 4 was promoted after the first rollback: replacing it by the withdrawn 3
        # is no undo of anything 4 stood in for, so 4 must not come back.
        ("+1 +2 +3 < +4 <3 <", "232"),
        ("+1 +2 +3 < +4 < <4 <", "2242"),
    ],
)
def test_a_rollback_after_an_undo_restores_the_version_that_was_good(
    tmp_path: Path, db: Path, steps: str, restored: str
) -> None:
    assert "".join(_steps(tmp_path, db, steps)) == restored


@pytest.mark.parametrize(
    ("steps", "restored"),
    [
        ("+1 +2 +3 x2 <", "1"),  # goes past the archived 2
        ("+1 +2 +3 x2 <2 +4 <", "22"),  # named, so in production again: eligible again
        ("+1 +2 +3 x2 <2 +4 x2 <", "21"),  # the last exit counts
        ("+1 +2 +3 < <3 x3 <", "232"),  # 2 left by the undo, which does not withdraw it
    ],
)
def test_automatic_rollback_skips_a_version_an_operator_archived(
    tmp_path: Path, db: Path, steps: str, restored: str
) -> None:
    assert "".join(_steps(tmp_path, db, steps)) == restored


@pytest.mark.parametrize(
    ("steps", "named"),
    [("+1 +2 +3 < x2", "2"), ("+1 x1 +2", "1"), ("+1 +2 x1", "1")],  # the first: as reported
)
def test_only_an_archived_version_left_is_a_refusal_and_can_be_named(
    tmp_path: Path, db: Path, steps: str, named: str
) -> None:
    _steps(tmp_path, db, steps)
    before = {a["version"]: a["status"] for a in service.list_assets(None, None, db_path=db)}
    with pytest.raises(service.RollbackError, match="an operator archived.*--to") as refused:
        service.rollback_asset("t", None, actor="sre", db_path=db)
    archived = {v["version"]: v["archived_by_operator"] for v in refused.value.versions}
    assert archived[f"{named}.0.0"] is True
    assert {a["version"]: a["status"] for a in service.list_assets(None, None, db_path=db)} == before
    assert _steps(tmp_path, db, f"<{named}") == [named]


@pytest.mark.parametrize("steps", ["+1 +2 <", "+1 +2 +3 < <"])
def test_only_withdrawn_versions_left_is_a_refusal(
    tmp_path: Path, db: Path, steps: str
) -> None:
    _steps(tmp_path, db, steps)
    with pytest.raises(service.RollbackError, match="earlier rollback withdrew") as refused:
        service.rollback_asset("t", None, actor="sre", db_path=db)
    assert refused.value.versions  # each can still be named
    assert not any(v["archived_by_operator"] for v in refused.value.versions)


@pytest.mark.parametrize("via", ["rollback", None])
def test_a_history_that_cannot_tell_refuses_and_asks_for_a_version(
    tmp_path: Path, db: Path, via: str | None
) -> None:
    """2.0.0 was archived by a writer that left no restore row, or no row at all."""
    _steps(tmp_path, db, "+1 +2 +3")
    conn = get_connection(db)
    row = conn.execute("SELECT * FROM assets WHERE version = '2.0.0'").fetchone()
    conn.execute("UPDATE assets SET status = 'archived' WHERE version = '2.0.0'")
    if via is not None:
        record_status_change(
            conn, asset_name="t", version="2.0.0", from_status="production",
            to_status="archived", changed_at=row["promoted_at"], changed_by="old",
            via=via, asset_id=row["id"], spec_sha256=spec_digest(row["spec_json"]),
        )
    conn.commit()
    conn.close()

    with pytest.raises(service.RollbackError, match="--to") as refused:
        service.rollback_asset("t", None, actor="sre", db_path=db)
    assert refused.value.versions == [
        {"version": "2.0.0", "archived_by_operator": None},
        {"version": "1.0.0", "archived_by_operator": False},
    ]
    assert service.get_asset("t", "3.0.0", db_path=db)["status"] == "production"
    assert _steps(tmp_path, db, "<2") == ["2"]
