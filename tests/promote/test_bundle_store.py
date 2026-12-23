"""Tests for PromoteBundleStore."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from novafabric.promote.bundle_store import PromoteBundleStore
from novafabric.promote.exceptions import BundleNotFoundError, UnsafeBundleIdError

CAPSULE_ID = "cap-test-001"
FAKE_ENVELOPE = b'{"payload":"dGVzdA","payloadType":"proposal","signatures":[]}'


def test_put_and_get_proposal(local_bundle_store: PromoteBundleStore) -> None:
    uuid = local_bundle_store.put_proposal(CAPSULE_ID, FAKE_ENVELOPE)
    assert uuid  # non-empty
    recovered = local_bundle_store.get_proposal(CAPSULE_ID, uuid)
    assert recovered == FAKE_ENVELOPE


def test_list_proposals_empty(local_bundle_store: PromoteBundleStore) -> None:
    result = local_bundle_store.list_proposals("nonexistent-cap")
    assert result == []


def test_list_proposals_returns_uuids(local_bundle_store: PromoteBundleStore) -> None:
    uuid1 = local_bundle_store.put_proposal(CAPSULE_ID, FAKE_ENVELOPE)
    uuids = local_bundle_store.list_proposals(CAPSULE_ID)
    assert uuid1 in uuids


def test_get_proposal_not_found(local_bundle_store: PromoteBundleStore) -> None:
    with pytest.raises(BundleNotFoundError):
        local_bundle_store.get_proposal(CAPSULE_ID, "00000000-0000-0000-0000-000000000000")


def test_put_and_get_approval(local_bundle_store: PromoteBundleStore) -> None:
    proposal_uuid = local_bundle_store.put_proposal(CAPSULE_ID, FAKE_ENVELOPE)
    approval_env = b'{"payload":"YXBwcm92YWw","payloadType":"approval","signatures":[]}'
    approval_uuid = local_bundle_store.put_approval(CAPSULE_ID, approval_env, proposal_uuid)
    assert approval_uuid  # non-empty
    recovered = local_bundle_store.get_approval(CAPSULE_ID, proposal_uuid)
    assert recovered == approval_env


def test_get_approval_not_found(local_bundle_store: PromoteBundleStore) -> None:
    with pytest.raises(BundleNotFoundError):
        local_bundle_store.get_approval(CAPSULE_ID, "no-such-proposal-uuid")


def test_multiple_capsules_isolated(local_bundle_store: PromoteBundleStore) -> None:
    uuid_a = local_bundle_store.put_proposal("cap-a", FAKE_ENVELOPE)
    uuid_b = local_bundle_store.put_proposal("cap-b", FAKE_ENVELOPE)
    assert uuid_a not in local_bundle_store.list_proposals("cap-b")
    assert uuid_b not in local_bundle_store.list_proposals("cap-a")



# -- an id that is not one path segment never reaches a file outside the store ---------
#
# Each test plants a real, well-formed bundle file exactly where the unchecked join
# would land, so a store that followed the id would return it.

_PLANTED = b"PLANTED-OUTSIDE-THE-STORE"
_PLANTED_DOC = json.dumps(
    {"envelope": _PLANTED.decode(), "valid_until": "2999-01-01T00:00:00+00:00"}
)


def _plant(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_PLANTED_DOC, encoding="utf-8")
    return path


def _capsule_id_traversals(base: Path) -> list[tuple[str, Path]]:
    """``(capsule_id, directory the store would read)`` for a ``..`` and an absolute id."""
    # A real bundle makes <base>/promote exist, so "promote/.." resolves to <base>.
    (base / "promote" / CAPSULE_ID).mkdir(parents=True, exist_ok=True)
    outside = base.parent / f"{base.name}-elsewhere"
    return [("..", base), (str(outside), outside)]


def test_reads_never_follow_a_traversing_capsule_id(
    local_bundle_store: PromoteBundleStore, tmp_path: Path
) -> None:
    for capsule_id, target in _capsule_id_traversals(tmp_path):
        _plant(target / "proposal" / "planted.json")
        _plant(target / "approval" / "planted.json")
        _plant(target / "bypass" / "planted.json")

        assert local_bundle_store.list_proposals(capsule_id) == []
        assert local_bundle_store.list_bypasses(capsule_id) == []
        for read in (
            local_bundle_store.get_proposal,
            local_bundle_store.get_approval,
            local_bundle_store.get_bypass,
            local_bundle_store.get_bypass_valid_until,
        ):
            with pytest.raises(BundleNotFoundError):
                read(capsule_id, "planted")


def test_reads_never_follow_a_traversing_bundle_uuid(
    local_bundle_store: PromoteBundleStore, tmp_path: Path
) -> None:
    # Real bundle directories for CAPSULE_ID, so "<kind>/../../../x" resolves.
    proposal_uuid = local_bundle_store.put_proposal(CAPSULE_ID, FAKE_ENVELOPE)
    local_bundle_store.put_approval(CAPSULE_ID, FAKE_ENVELOPE, proposal_uuid)
    (tmp_path / "promote" / CAPSULE_ID / "bypass").mkdir()
    # <base>/promote/<capsule>/<kind>/../../../planted.json is <base>/planted.json.
    _plant(tmp_path / "planted.json")
    absolute = _plant(tmp_path.parent / f"{tmp_path.name}-abs" / "planted.json")
    for uuid in ("../../../planted", str(absolute.with_suffix(""))):
        for read in (
            local_bundle_store.get_proposal,
            local_bundle_store.get_approval,
            local_bundle_store.get_bypass,
            local_bundle_store.get_bypass_valid_until,
        ):
            with pytest.raises(BundleNotFoundError):
                read(CAPSULE_ID, uuid)


_UNSAFE_IDS = ["..", "../x", "/abs/x", "a/b", "nul\x00byte", "", "runs/01KZ"]


@pytest.mark.parametrize("bad", _UNSAFE_IDS)
def test_put_proposal_refuses_an_unsafe_capsule_id(
    local_bundle_store: PromoteBundleStore, tmp_path: Path, bad: str
) -> None:
    before = sorted(tmp_path.rglob("*"))
    with pytest.raises(UnsafeBundleIdError, match="not a run id"):
        local_bundle_store.put_proposal(bad, FAKE_ENVELOPE)
    assert sorted(tmp_path.rglob("*")) == before  # nothing created


@pytest.mark.parametrize("bad", _UNSAFE_IDS)
def test_put_approval_refuses_an_unsafe_capsule_id_or_proposal_uuid(
    local_bundle_store: PromoteBundleStore, tmp_path: Path, bad: str
) -> None:
    before = sorted(tmp_path.rglob("*"))
    with pytest.raises(UnsafeBundleIdError):
        local_bundle_store.put_approval(bad, FAKE_ENVELOPE, "00000000-0000")
    with pytest.raises(UnsafeBundleIdError):
        local_bundle_store.put_approval(CAPSULE_ID, FAKE_ENVELOPE, bad)
    assert sorted(tmp_path.rglob("*")) == before


@pytest.mark.parametrize("bad", _UNSAFE_IDS)
def test_put_bypass_refuses_an_unsafe_capsule_id_before_staging_or_auditing(
    local_bundle_store: PromoteBundleStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bad: str,
) -> None:
    import novafabric.promote.bundle_store as store_mod

    def _no_audit(**_kwargs: object) -> None:
        raise AssertionError("an unsafe id must be refused before the audit entry")

    monkeypatch.setattr(store_mod, "_audit_bypass_created", _no_audit)
    before = sorted(tmp_path.rglob("*"))
    with pytest.raises(UnsafeBundleIdError):
        local_bundle_store.put_bypass(bad, FAKE_ENVELOPE, "2999-01-01T00:00:00+00:00")
    assert sorted(tmp_path.rglob("*")) == before


def test_unsafe_bundle_id_error_is_a_value_error() -> None:
    assert issubclass(UnsafeBundleIdError, ValueError)


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork and RLIMIT_FSIZE")
def test_failed_approval_rewrite_keeps_the_stored_approval(
    local_bundle_store: PromoteBundleStore,
) -> None:
    """A write that stops part way must not leave a truncated approval behind."""
    import multiprocessing
    import resource
    import signal

    proposal = local_bundle_store.put_proposal(CAPSULE_ID, FAKE_ENVELOPE)
    local_bundle_store.put_approval(CAPSULE_ID, FAKE_ENVELOPE, proposal)

    def _rewrite_with_a_small_file_limit() -> None:
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
        resource.setrlimit(resource.RLIMIT_FSIZE, (16, 16))
        try:
            local_bundle_store.put_approval(CAPSULE_ID, b"x" * 4096, proposal)
        except OSError:
            os._exit(7)
        os._exit(0)

    child = multiprocessing.get_context("fork").Process(
        target=_rewrite_with_a_small_file_limit
    )
    child.start()
    child.join(timeout=30)

    assert child.exitcode == 7
    assert local_bundle_store.get_approval(CAPSULE_ID, proposal) == FAKE_ENVELOPE
