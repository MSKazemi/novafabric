"""Registry writes that must not be lost, half-done or recorded as something else."""
from __future__ import annotations

import base64
import threading
from pathlib import Path
from typing import Any

import pytest
import yaml
from cryptography.hazmat.primitives import serialization

import novafabric.registry.protected_labels as pl
import novafabric.registry.service as service
import novafabric.trust.keyring as kr
from novafabric.eval.runner import run_evals
from novafabric.policy import PolicyDecision
from novafabric.registry.labels import get_label, set_label
from novafabric.registry.prompts import register_prompt_version
from novafabric.registry.signers import approval_payload, proposal_payload
from novafabric.registry.store import get_connection
from novafabric.spec.models import AssetStatus
from novafabric.spec.validator import validate_spec


@pytest.fixture(autouse=True)
def _signers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(kr, "_KEYRING_DIR", tmp_path / "keyring")
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    rows = []
    for ident in ("alice", "bob", "carol"):
        key, _ = kr.ensure_keypair(ident, create=True)
        raw = key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
        rows.append(
            {
                "identity": ident,
                "public_key": base64.b64encode(raw).decode(),
                "roles": ["proposer", "approver"],
            }
        )
    trust = tmp_path / "promote-signers.yaml"
    trust.write_text(yaml.safe_dump({"signers": rows}), encoding="utf-8")
    monkeypatch.setenv("NOVAFABRIC_PROMOTE_SIGNERS", str(trust))


def _register(tmp_path: Path, db: Path, asset_type: str = "tool", extra: str = "") -> None:
    path = tmp_path / "asset.yaml"
    path.write_text(
        f'novafabric_spec_version: "1"\nasset_type: {asset_type}\nname: thing\n'
        f"version: 1.0.0\n{extra}",
        encoding="utf-8",
    )
    service.register_asset(validate_spec(path), path, db_path=db)


def _propose(db: Path, to: AssetStatus, who: str = "alice") -> dict[str, Any]:
    key, fingerprint = kr.ensure_keypair(who)
    proposal_id = service.new_proposal_id()
    payload = proposal_payload(
        proposal_id=proposal_id, name="thing", version="1.0.0", to_status=to.value,
        spec_sha256=service.asset_spec_sha256("thing", "1.0.0", db),
    )
    return service.propose_promotion(
        "thing", "1.0.0", to, who, fingerprint,
        base64.b64encode(key.sign(payload)).decode(),
        db_path=db, proposal_id=proposal_id,
    )


def _open_proposals(db: Path) -> list[str]:
    conn = get_connection(db)
    try:
        return [
            str(row["proposal_id"])
            for row in conn.execute(
                "SELECT proposal_id FROM promotion_proposals WHERE state = 'open'"
            )
        ]
    finally:
        conn.close()


class _DenyingEngine:
    def evaluate(self, inp: Any) -> PolicyDecision:
        return PolicyDecision(allow=False, reason="no", decision_id="d-1")


def test_forcing_past_a_policy_denial_is_recorded_as_forced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "registry.db"
    _register(tmp_path, db)  # not an agent: only the policy gate can refuse it
    monkeypatch.setattr(service, "get_policy_engine", _DenyingEngine)

    with pytest.raises(service.PromotionBlockedError):
        service.promote_asset("thing", "1.0.0", AssetStatus.staging, "u", db_path=db)
    record = service.promote_asset(
        "thing", "1.0.0", AssetStatus.staging, "u", force=True, db_path=db
    )

    assert record["forced_promotion"] is True


def test_force_that_overrides_nothing_is_not_recorded_as_forced(tmp_path: Path) -> None:
    db = tmp_path / "registry.db"
    _register(tmp_path, db)

    record = service.promote_asset(
        "thing", "1.0.0", AssetStatus.staging, "u", force=True, db_path=db
    )

    assert record["forced_promotion"] is False


def test_a_proposal_overtaken_by_a_direct_promotion_is_superseded(tmp_path: Path) -> None:
    db = tmp_path / "registry.db"
    _register(tmp_path, db)
    stale = _propose(db, AssetStatus.staging)
    service.promote_asset("thing", "1.0.0", AssetStatus.staging, "u", db_path=db)

    fresh = _propose(db, AssetStatus.production)

    assert fresh["superseded"] == stale["proposal_id"]
    assert _open_proposals(db) == [fresh["proposal_id"]]


def test_a_proposal_that_can_still_be_approved_is_not_superseded(tmp_path: Path) -> None:
    db = tmp_path / "registry.db"
    _register(tmp_path, db)
    first = _propose(db, AssetStatus.production)

    with pytest.raises(service.SoDViolationError):
        _propose(db, AssetStatus.staging, who="carol")

    assert _open_proposals(db) == [first["proposal_id"]]


def test_two_concurrent_proposals_leave_one_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "registry.db"
    _register(tmp_path, db)
    real_now = service._now
    outcome: list[Any] = []
    threads: list[threading.Thread] = []

    def other() -> None:
        try:
            outcome.append(_propose(db, AssetStatus.production, who="carol"))
        except Exception as exc:
            outcome.append(exc)

    def hooked() -> str:  # start the second writer after the first has looked
        if not threads:
            threads.append(threading.Thread(target=other))
            threads[0].start()
            threads[0].join(timeout=1.0)  # times out when it waits for our lock
        return real_now()

    monkeypatch.setattr(service, "_now", hooked)
    _propose(db, AssetStatus.staging)
    threads[0].join(timeout=30)

    assert len(_open_proposals(db)) == 1
    assert isinstance(outcome[0], service.SoDViolationError), outcome


def test_a_pending_move_cannot_overwrite_a_pointer_moved_since(tmp_path: Path) -> None:
    db = tmp_path / "registry.db"
    for body in ("v1", "v2", "v3"):
        register_prompt_version(prompt_id="triage", template=body, db_path=db)
    set_label("triage", "production", "1", db_path=db)
    pl.protect_label("triage", "production", db_path=db)
    move = pl.propose_move("triage", "production", "2", identity="alice", db_path=db)
    change = pl.propose_protection_change(
        "triage", "production", protected=False, identity="alice", db_path=db
    )
    pl.approve_protection_change(
        "triage", "production", change["change_id"], identity="bob", db_path=db
    )
    set_label("triage", "production", "3", db_path=db)

    with pytest.raises(pl.MoveStateError, match="proposed to move it from 1"):
        pl.approve_move(
            "triage", "production", move["move_id"], identity="bob", db_path=db
        )
    assert get_label("triage", "production", db_path=db)["target_version"] == "3"

    record, detail = pl.approve_move(
        "triage", "production", move["move_id"], identity="bob", reject=True, db_path=db
    )
    assert detail == "rejected" and record["state"] == "rejected"


def _declared_edges(db: Path) -> tuple[int, int]:
    conn = get_connection(db)
    try:
        assets = conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0]
        edges = conn.execute("SELECT COUNT(*) FROM lineage_edges").fetchone()[0]
        return int(assets), int(edges)
    finally:
        conn.close()


def test_unregister_fails_whole_when_its_lineage_edges_cannot_be_deleted(
    tmp_path: Path,
) -> None:
    db = tmp_path / "registry.db"
    _register(tmp_path, db, extra="dependencies: [dep@1.0.0]\n")
    conn = get_connection(db)
    conn.execute(
        "CREATE TRIGGER refuse BEFORE DELETE ON lineage_edges "
        "BEGIN SELECT RAISE(ABORT, 'refused'); END"
    )
    conn.commit()
    conn.close()

    with pytest.raises(Exception, match="refused"):
        service.unregister_asset("thing", "1.0.0", actor="u", db_path=db)

    assert _declared_edges(db) == (1, 1)


def test_evaluating_an_asset_with_no_spec_block_is_a_failure_not_a_crash(
    tmp_path: Path,
) -> None:
    db = tmp_path / "registry.db"
    _register(tmp_path, db, asset_type="prompt")

    assert run_evals("thing", "1.0.0", db_path=db) == {"passed": False, "suites": []}


def test_a_refused_approval_does_not_reopen_beside_a_newer_proposal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "registry.db"
    _register(tmp_path, db)
    first = _propose(db, AssetStatus.staging)
    key, fingerprint = kr.ensure_keypair("bob")
    payload = approval_payload(
        proposal_id=first["proposal_id"], name="thing", version="1.0.0",
        to_status="staging",
        proposer_sig=str(service.get_open_proposal("thing", "1.0.0", db)["proposer_sig"]),
        spec_sha256=service.asset_spec_sha256("thing", "1.0.0", db),
    )
    newer: list[dict[str, Any]] = []

    def refuse(*args: Any, **kwargs: Any) -> None:
        newer.append(_propose(db, AssetStatus.production, who="carol"))
        raise service.PromotionBlockedError("refused")

    monkeypatch.setattr(service, "promote_asset", refuse)
    with pytest.raises(service.PromotionBlockedError):
        service.approve_promotion(
            "thing", "1.0.0", "bob", fingerprint,
            base64.b64encode(key.sign(payload)).decode(), db_path=db,
        )

    assert _open_proposals(db) == [newer[0]["proposal_id"]]
