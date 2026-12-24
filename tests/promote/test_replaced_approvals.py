"""A later approval of a proposal takes the place of the earlier one and keeps it."""

from __future__ import annotations

import json
import multiprocessing
import os
import shutil
import uuid
from pathlib import Path

import pytest
from _promote_capsule import make_capsule
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.promote import bundle_store as bundle_store_module
from novafabric.promote.bundle_store import PromoteBundleStore
from novafabric.promote.capsule_digest import capsule_content_digest
from novafabric.promote.policy_store import PolicyStore
from novafabric.promote.predicates import (
    APPROVAL_PAYLOAD_TYPE,
    PROPOSAL_PAYLOAD_TYPE,
    build_approval_predicate,
    build_policy_predicate,
    build_proposal_predicate,
    sign_promote_envelope,
)
from novafabric.promote.state_migration import migrate
from novafabric.promote.verifier import replaced_decisions, verify_sod

CAPSULE = "cap-approved-twice"
KEYS = Path(__file__).resolve().parents[1] / "fixtures" / "promote" / "keys"
ONE, TWO, THREE = b'{"n":1}', b'{"n":2}', b'{"n":3}'


def _folder(base: Path, kind: str = "approval-replaced") -> Path:
    return base / "promote" / CAPSULE / kind


def _names(base: Path) -> set[str]:
    folder = _folder(base)
    return {path.name for path in folder.iterdir()} if folder.exists() else set()


# -- the store -----------------------------------------------------------------


def test_a_first_approval_keeps_nothing(tmp_path: Path) -> None:
    store = PromoteBundleStore(tmp_path)
    store.put_approval(CAPSULE, ONE, "prop")
    assert not _folder(tmp_path).exists()
    assert store.replaced_approvals(CAPSULE) == []


def test_every_earlier_approval_is_kept_byte_for_byte(tmp_path: Path) -> None:
    store = PromoteBundleStore(tmp_path)
    current = store.approval_path(CAPSULE, "prop")
    first = store.put_approval(CAPSULE, ONE, "prop")
    first_file = current.read_bytes()
    second = store.put_approval(CAPSULE, TWO, "prop")
    second_file = current.read_bytes()
    store.put_approval(CAPSULE, THREE, "prop")

    assert store.get_approval(CAPSULE, "prop") == THREE
    assert (_folder(tmp_path) / f"prop.{first}.json").read_bytes() == first_file
    assert (_folder(tmp_path) / f"prop.{second}.json").read_bytes() == second_file
    kept = store.replaced_approvals(CAPSULE)
    assert {(k.proposal_uuid, k.approval_uuid, k.envelope) for k in kept} == {
        ("prop", first, ONE),
        ("prop", second, TWO),
    }


@pytest.mark.parametrize(
    "content",
    [
        b"not json",
        b"[]",
        b'{"envelope": "x"}',
        b'{"approval_uuid": "../../x"}',
        b'{"approval_uuid": 7}',
    ],
)
def test_a_damaged_approval_is_kept_too(tmp_path: Path, content: bytes) -> None:
    store = PromoteBundleStore(tmp_path)
    current = store.approval_path(CAPSULE, "prop")
    current.parent.mkdir(parents=True)
    current.write_bytes(content)

    store.put_approval(CAPSULE, TWO, "prop")

    (name,) = _names(tmp_path)
    assert name.startswith("prop.sha256-")
    assert (_folder(tmp_path) / name).read_bytes() == content
    (kept,) = store.replaced_approvals(CAPSULE)
    assert kept.approval_uuid is None


def test_a_kept_approval_is_never_overwritten(tmp_path: Path) -> None:
    """Two different files that name the same approval id are both kept."""
    store = PromoteBundleStore(tmp_path)
    first = store.put_approval(CAPSULE, ONE, "prop")
    store.put_approval(CAPSULE, TWO, "prop")
    current = store.approval_path(CAPSULE, "prop")
    current.write_text(json.dumps({"envelope": "other", "approval_uuid": first}))

    store.put_approval(CAPSULE, THREE, "prop")

    kept = store.replaced_approvals(CAPSULE)
    assert [k.approval_uuid for k in kept] == [first, first]
    assert {k.envelope for k in kept} == {ONE, b"other"}


def test_when_the_earlier_approval_cannot_be_kept_nothing_is_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = PromoteBundleStore(tmp_path)
    store.put_approval(CAPSULE, ONE, "prop")

    def full(*args: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(bundle_store_module, "copy_new", full)
    with pytest.raises(OSError, match="No space"):
        store.put_approval(CAPSULE, TWO, "prop")
    assert store.get_approval(CAPSULE, "prop") == ONE


def test_an_interrupted_replacement_is_finished_by_the_next_approval(tmp_path: Path) -> None:
    """Stopped after the copy: the approval still counts, so it is not listed as replaced."""
    store = PromoteBundleStore(tmp_path)
    first = store.put_approval(CAPSULE, ONE, "prop")
    _folder(tmp_path).mkdir()
    shutil.copy(store.approval_path(CAPSULE, "prop"), _folder(tmp_path) / f"prop.{first}.json")
    assert store.replaced_approvals(CAPSULE) == []

    store.put_approval(CAPSULE, TWO, "prop")
    assert [k.approval_uuid for k in store.replaced_approvals(CAPSULE)] == [first]


def _approve(base: str, number: int) -> None:
    PromoteBundleStore(Path(base)).put_approval(CAPSULE, json.dumps({"n": number}).encode(), "prop")


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs POSIX locks")
def test_approvals_made_at_the_same_time_are_all_kept(tmp_path: Path) -> None:
    context = multiprocessing.get_context("fork")
    workers = [context.Process(target=_approve, args=(str(tmp_path), n)) for n in range(8)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(60)
    assert [worker.exitcode for worker in workers] == [0] * 8
    store = PromoteBundleStore(tmp_path)
    envelopes = {k.envelope for k in store.replaced_approvals(CAPSULE)}
    envelopes.add(store.get_approval(CAPSULE, "prop"))
    assert envelopes == {json.dumps({"n": n}).encode() for n in range(8)}


def test_an_approval_hidden_in_an_older_directory_is_listed(tmp_path: Path) -> None:
    old, new = tmp_path / "old", tmp_path / "new"
    first = PromoteBundleStore(old).put_approval(CAPSULE, ONE, "prop")
    store = PromoteBundleStore(new, fallback_dirs=(old,))
    assert store.replaced_approvals(CAPSULE) == []  # it is the one that counts
    store.put_approval(CAPSULE, TWO, "prop")
    assert [k.approval_uuid for k in store.replaced_approvals(CAPSULE)] == [first]


def test_the_migration_copies_the_kept_approvals(tmp_path: Path) -> None:
    old, new = tmp_path / "old", tmp_path / "new"
    before = PromoteBundleStore(old)
    first = before.put_approval(CAPSULE, ONE, "prop")
    before.put_approval(CAPSULE, TWO, "prop")
    items = migrate(new, [old], apply=True)
    assert {item.status for item in items} == {"copy"}
    assert [k.approval_uuid for k in PromoteBundleStore(new).replaced_approvals(CAPSULE)] == [first]


@pytest.mark.parametrize("capsule_id", ["../other", "a/b", "/etc", "", "x\x00"])
def test_an_unsafe_capsule_id_lists_nothing(tmp_path: Path, capsule_id: str) -> None:
    assert PromoteBundleStore(tmp_path).replaced_approvals(capsule_id) == []


# -- what the verifier and `nova seal verify` say ------------------------------


def _signed(payload: dict[str, object], kind: str, who: str) -> bytes:
    return sign_promote_envelope(
        json.dumps(payload).encode(), kind, KEYS / f"{who}.pem", KEYS / f"{who}_cert.pem"
    )


@pytest.fixture
def proposed(tmp_path: Path) -> tuple[Path, Path, bytes, str]:
    """A capsule with a policy and a proposal: (policy db, bundle root, proposal, its id)."""
    database, root = tmp_path / "merkle.db", tmp_path / "bundles"
    policies = PolicyStore(database)
    version = policies.put(json.dumps(build_policy_predicate(["proposer"], ["approver"])))
    policies.close()
    capsule_dir = make_capsule(CAPSULE)
    predicate = build_proposal_predicate(
        capsule_id=CAPSULE,
        capsule_digest_hex=capsule_content_digest(capsule_dir),
        target_env="staging",
        justification="All checks passed and the change was reviewed.",
        proposer_subject="proposer",
        policy_version=str(version),
    )
    envelope = _signed(predicate, PROPOSAL_PAYLOAD_TYPE, "proposer")
    return database, root, envelope, PromoteBundleStore(root).put_proposal(CAPSULE, envelope)


def _verify(database: Path, root: Path) -> tuple[int, str]:
    result = CliRunner().invoke(
        app, ["seal", "verify", CAPSULE, "--db", str(database), "--data-dir", str(root)]
    )
    return result.exit_code, result.output


def test_seal_verify_names_every_kept_approval(proposed: tuple[Path, Path, bytes, str]) -> None:
    database, root, proposal, proposal_uuid = proposed
    store = PromoteBundleStore(root)
    rejected = build_approval_predicate(proposal, "rejected", "approver")
    approved = build_approval_predicate(proposal, "approved", "approver")
    ids = [
        store.put_approval(
            CAPSULE, _signed(predicate, APPROVAL_PAYLOAD_TYPE, "approver"), proposal_uuid
        )
        for predicate in (rejected, approved, approved)
    ]

    code, output = _verify(database, root)

    assert code == 0, output
    assert (
        f"  replaced approval {ids[0]}: rejected\n"
        f"    proposal:   {proposal_uuid}\n"
        "    signed by:  approver\n"
        f"    signed at:  {rejected['timestamp']}\n"
    ) in output
    assert f"  replaced approval {ids[1]}: approved\n" in output
    assert ids[2] not in output


def test_a_kept_approval_never_makes_a_rejected_capsule_pass(
    proposed: tuple[Path, Path, bytes, str],
) -> None:
    database, root, proposal, proposal_uuid = proposed
    store = PromoteBundleStore(root)
    for decision in ("approved", "rejected"):
        predicate = build_approval_predicate(proposal, decision, "approver")
        store.put_approval(
            CAPSULE, _signed(predicate, APPROVAL_PAYLOAD_TYPE, "approver"), proposal_uuid
        )
    code, output = _verify(database, root)
    assert code == 8, output
    assert ": approved\n" in output


@pytest.mark.parametrize("case", ["damaged", "other proposal", "not signed"])
def test_a_kept_file_that_proves_nothing_is_named_and_changes_no_result(
    proposed: tuple[Path, Path, bytes, str], case: str
) -> None:
    database, root, proposal, proposal_uuid = proposed
    store = PromoteBundleStore(root)
    predicate = build_approval_predicate(proposal, "approved", "approver")
    good = _signed(predicate, APPROVAL_PAYLOAD_TYPE, "approver")
    store.put_approval(CAPSULE, good, proposal_uuid)
    other = {**predicate, "proposal_digest": {"sha256": "0" * 64}}
    content = {
        "damaged": b"\xff\x00",
        "other proposal": json.dumps(
            {"envelope": _signed(other, APPROVAL_PAYLOAD_TYPE, "approver").decode()}
        ).encode(),
        "not signed": json.dumps({"envelope": "{}", "approval_uuid": str(uuid.uuid4())}).encode(),
    }[case]
    _folder(root).mkdir()
    (_folder(root) / f"{proposal_uuid}.[red]x.json").write_bytes(content)

    code, output = _verify(database, root)

    assert code == 0, output
    assert "not established" in output
    (kept,) = replaced_decisions(CAPSULE, store)
    assert kept.decision is None and kept.approver_subject is None
    policies = PolicyStore(database, read_only=True)
    assert verify_sod(CAPSULE, policies, store).passed


def test_an_approval_that_cannot_be_stored_is_an_error_not_a_traceback(
    proposed: tuple[Path, Path, bytes, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, root, _, proposal_uuid = proposed

    def full(*args: object, **kwargs: object) -> str:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(PromoteBundleStore, "put_approval", full)
    result = CliRunner().invoke(
        app,
        ["seal", "approve", proposal_uuid, "--capsule-id", CAPSULE,
         "--key", str(KEYS / "approver.pem"), "--cert", str(KEYS / "approver_cert.pem"),
         "--data-dir", str(root)],
        input="y\n",
    )
    assert result.exit_code == 1
    assert "Nothing was approved" in result.output
    assert "Approval recorded" not in result.output
