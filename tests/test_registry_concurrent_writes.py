"""Two registry writers at once must not undo each other's decision.

Each test starts the second writer from inside the first one, after the first
has read the state it judges and before it writes.
"""
from __future__ import annotations

import base64
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from cryptography.hazmat.primitives import serialization

import novafabric.registry.prompts as prompts
import novafabric.registry.protected_labels as pl
import novafabric.registry.service as service
import novafabric.trust.keyring as kr
from novafabric.registry.labels import label_history
from novafabric.registry.prompts import register_prompt_version
from novafabric.registry.signers import approval_payload, proposal_payload
from novafabric.registry.store import get_connection, spec_digest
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


@pytest.fixture()
def db_path(tmp_path: Path) -> Path:
    path = tmp_path / "registry.db"
    for body in ("v1 body", "v2 body"):
        register_prompt_version(prompt_id="triage", template=body, db_path=path)
    return path


def _interleave(
    monkeypatch: pytest.MonkeyPatch, module: Any, name: str, other: Callable[[], Any]
) -> Callable[[], list[Any]]:
    """Run *other* in a thread during the first call of ``module.name``.

    The returned callable joins the thread and gives ``[result-or-exception]``.
    """
    real = getattr(module, name)
    outcome: list[Any] = []
    threads: list[threading.Thread] = []

    def run() -> None:
        try:
            outcome.append(other())
        except Exception as exc:
            outcome.append(exc)

    def hooked(*args: Any, **kwargs: Any) -> Any:
        if not threads:
            threads.append(threading.Thread(target=run))
            threads[0].start()
            threads[0].join(timeout=1.0)  # times out when it waits for our lock
        return real(*args, **kwargs)

    monkeypatch.setattr(module, name, hooked)

    def finish() -> list[Any]:
        threads[0].join(timeout=30)
        return outcome

    return finish


def test_a_rejected_move_cannot_be_applied_by_a_concurrent_approval(
    db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pl.protect_label("triage", "production", db_path=db_path)
    move = pl.propose_move("triage", "production", "1", identity="alice", db_path=db_path)
    finish = _interleave(
        monkeypatch,
        pl,
        "_verify_maker",
        lambda: pl.approve_move(
            "triage", "production", move["move_id"],
            identity="carol", reject=True, db_path=db_path,
        ),
    )
    pl.approve_move("triage", "production", move["move_id"], identity="bob", db_path=db_path)
    (rejection,) = finish()

    assert isinstance(rejection, pl.MoveStateError), rejection  # too late, and told so
    assert pl.get_move("triage", move["move_id"], db_path=db_path)["state"] == "applied"
    assert len(label_history("triage", "production", db_path=db_path)) == 1


def test_a_rejected_protection_change_cannot_be_applied(
    db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pl.protect_label("triage", "production", db_path=db_path)
    change = pl.propose_protection_change(
        "triage", "production", protected=False, identity="alice", db_path=db_path
    )
    args = ("triage", "production", change["change_id"])
    finish = _interleave(
        monkeypatch,
        pl,
        "_verify_change_maker",
        lambda: pl.approve_protection_change(
            *args, identity="carol", reject=True, db_path=db_path
        ),
    )
    pl.approve_protection_change(*args, identity="bob", db_path=db_path)
    (rejection,) = finish()

    assert isinstance(rejection, pl.MoveStateError), rejection


def test_a_concurrent_protect_cannot_lower_the_required_approvals(
    db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pl.protect_label("triage", "production", db_path=db_path)
    finish = _interleave(
        monkeypatch,
        pl,
        "is_protection_relaxation",
        lambda: pl.protect_label(
            "triage", "production", required_approvals=2, db_path=db_path
        ),
    )
    pl.protect_label(
        "triage", "production", required_approvals=3, db_path=db_path
    )
    (second,) = finish()

    assert isinstance(second, pl.ProtectionRelaxationRequiresApprovalError), second
    protection = pl.get_protection("triage", "production", db_path=db_path)
    assert protection is not None and protection["required_approvals"] == 3


def test_only_one_of_two_concurrent_proposals_is_pending(
    db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pl.protect_label("triage", "production", db_path=db_path)
    finish = _interleave(
        monkeypatch,
        pl,
        "ensure_keypair",
        lambda: pl.propose_move(
            "triage", "production", "2", identity="carol", db_path=db_path
        ),
    )
    pl.propose_move("triage", "production", "1", identity="alice", db_path=db_path)
    (second,) = finish()

    assert isinstance(second, pl.PendingMoveExistsError), second
    assert len(pl.list_moves("triage", state="pending", db_path=db_path)) == 1


def _status(db_path: Path, version: str) -> str | None:
    conn = get_connection(db_path)
    try:
        row = conn.execute(
            "SELECT status FROM assets WHERE name = 'triage' AND version = ?", (version,)
        ).fetchone()
    finally:
        conn.close()
    return None if row is None else str(row["status"])


def test_unregister_cannot_delete_a_version_promoted_meanwhile(
    db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    finish = _interleave(
        monkeypatch,
        service,
        "_row_to_dict",
        lambda: service.promote_asset(
            "triage", "1", AssetStatus.staging, actor="bob", db_path=db_path
        ),
    )
    service.unregister_asset("triage", "1", actor="alice", db_path=db_path)
    (promotion,) = finish()

    # The delete came first, so the promotion fails; never both succeed. Which
    # error depends on whether it had read the row before the delete committed.
    assert isinstance(
        promotion, (service.AssetNotFoundError, service.InvalidLifecycleTransitionError)
    ), promotion
    assert _status(db_path, "1") is None


def test_unregister_still_refuses_a_staging_version(db_path: Path) -> None:
    service.promote_asset("triage", "1", AssetStatus.staging, actor="bob", db_path=db_path)
    with pytest.raises(service.UnregisterBlockedError):
        service.unregister_asset("triage", "1", actor="alice", db_path=db_path)
    assert _status(db_path, "1") == "staging"


def _model_spec(tmp_path: Path, description: str = "first") -> tuple[Any, Path]:
    fixture = Path(__file__).parent / "fixtures" / "valid_model.yaml"
    body = yaml.safe_load(fixture.read_text(encoding="utf-8"))
    body.update(name="ranker", version="v1.0.0", description=description)
    path = tmp_path / f"model-{description}.yaml"
    path.write_text(yaml.safe_dump(body), encoding="utf-8")
    return validate_spec(path), path


def test_two_concurrent_registrations_give_one_duplicate_error(
    tmp_path: Path, db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec, path = _model_spec(tmp_path)
    finish = _interleave(
        monkeypatch,
        service,
        "_require_unused_production_version",
        lambda: service.register_asset(spec, path, db_path=db_path),
    )
    outcome: list[Any] = []
    try:
        outcome.append(service.register_asset(spec, path, db_path=db_path))
    except Exception as exc:
        outcome.append(exc)
    outcome += finish()

    errors = [o for o in outcome if isinstance(o, Exception)]
    assert [type(e) for e in errors] == [service.DuplicateAssetError], outcome


def test_register_cannot_reuse_a_version_that_reached_production_meanwhile(
    tmp_path: Path, db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec, path = _model_spec(tmp_path)

    def ship_and_remove() -> None:
        service.register_asset(spec, path, db_path=db_path)
        for status in (
            AssetStatus.staging,
            AssetStatus.production,
        ):
            service.promote_asset("ranker", "v1.0.0", status, actor="bob", db_path=db_path)
        service.unregister_asset("ranker", "v1.0.0", actor="bob", force=True, db_path=db_path)

    finish = _interleave(monkeypatch, service, "get_head_sha", ship_and_remove)
    with pytest.raises(service.DuplicateAssetError):
        service.register_asset(spec, path, db_path=db_path)
    assert finish() == [None]


def test_concurrent_identical_prompt_registrations_make_one_version(
    db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def add() -> tuple[dict[str, Any], bool]:
        return register_prompt_version(prompt_id="triage", template="v3", db_path=db_path)

    finish = _interleave(monkeypatch, prompts, "_next_prompt_version", add)
    record, created = add()
    ((other, other_created),) = finish()

    assert created is True and other_created is False
    assert other["version"] == record["version"]


def test_approve_leaves_no_sign_off_on_an_asset_unregistered_meanwhile(
    db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = get_connection(db_path)
    conn.execute("UPDATE assets SET status = 'pending_approval' WHERE version = '1'")
    conn.commit()
    conn.close()
    finish = _interleave(
        monkeypatch,
        service,
        "_now",
        lambda: service.unregister_asset(
            "triage", "1", actor="bob", force=True, db_path=db_path
        ),
    )
    service.approve_asset("triage", "1", approver="alice", db_path=db_path)
    finish()

    conn = get_connection(db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM approvals").fetchone()[0] == 0
    finally:
        conn.close()


def _propose_and_sign(db_path: Path, name: str, version: str) -> Callable[[], Any]:
    """Alice proposes ``name@version`` for staging; the result is bob's approval call."""
    (key_a, fp_a), (key_b, fp_b) = kr.ensure_keypair("alice"), kr.ensure_keypair("bob")
    pid = service.new_proposal_id()
    digest = spec_digest(service.get_asset(name, version, db_path=db_path)["spec_json"])
    maker_sig = base64.b64encode(
        key_a.sign(
            proposal_payload(
                proposal_id=pid, name=name, version=version,
                to_status="staging", spec_sha256=digest,
            )
        )
    ).decode()
    service.propose_promotion(
        name, version, AssetStatus.staging, "alice", fp_a, maker_sig,
        db_path=db_path, proposal_id=pid,
    )
    checker_sig = base64.b64encode(
        key_b.sign(
            approval_payload(
                proposal_id=pid, name=name, version=version, to_status="staging",
                proposer_sig=maker_sig, spec_sha256=digest,
            )
        )
    ).decode()
    return lambda: service.approve_promotion(
        name, version, "bob", fp_b, checker_sig, db_path=db_path
    )


def test_an_approval_never_promotes_content_registered_after_it_was_checked(
    tmp_path: Path, db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec, path = _model_spec(tmp_path)
    service.register_asset(spec, path, db_path=db_path)
    service.promote_asset(
        "ranker", "v1.0.0", AssetStatus.validated, actor="ci", db_path=db_path
    )
    approve = _propose_and_sign(db_path, "ranker", "v1.0.0")
    swapped, swapped_path = _model_spec(tmp_path, "second")

    def swap() -> None:
        service.unregister_asset("ranker", "v1.0.0", actor="bob", db_path=db_path)
        service.register_asset(swapped, swapped_path, db_path=db_path)
        service.promote_asset(
            "ranker", "v1.0.0", AssetStatus.validated, actor="ci", db_path=db_path
        )

    finish = _interleave(monkeypatch, service, "promote_asset", swap)
    with pytest.raises(service.InvalidLifecycleTransitionError, match="replaced"):
        approve()
    assert finish() == [None]
    assert service.get_asset("ranker", "v1.0.0", db_path=db_path)["status"] == "validated"
    assert service.get_open_proposal("ranker", "v1.0.0", db_path=db_path) is None
