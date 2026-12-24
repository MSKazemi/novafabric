"""A bundle file that cannot be read is reported, never counted and never a traceback."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import Result
from typer.testing import CliRunner

from novafabric.cli.seal_propose import seal_app
from novafabric.promote.bundle_store import PromoteBundleStore
from novafabric.promote.exceptions import BundleNotFoundError, DamagedBundleError
from novafabric.promote.policy_store import PolicyStore
from novafabric.promote.predicates import (
    PROPOSAL_PAYLOAD_TYPE,
    EnvelopeError,
    PromoteTrust,
    build_policy_predicate,
    build_proposal_predicate,
    sign_promote_envelope,
    verify_promote_envelope,
)
from novafabric.promote.verifier import verify_sod

_CAPSULE = "cap-damaged"

_DAMAGED = [
    b"",
    b"{not json",
    b"\xff\xfe",
    b"[]",
    b'"envelope"',
    b"{}",
    b'{"envelope": 1}',
    b'{"envelope": "\\ud800"}',
]


def _write_proposal(base: Path, content: bytes) -> None:
    path = base / "promote" / _CAPSULE / "proposal" / "p-1.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


@pytest.mark.parametrize("content", _DAMAGED)
def test_a_damaged_proposal_file_exits_11(tmp_path: Path, content: bytes) -> None:
    _write_proposal(tmp_path, content)

    result = verify_sod(
        _CAPSULE, PolicyStore(tmp_path / "m.db"), PromoteBundleStore(tmp_path)
    )

    assert result.passed is False
    assert result.exit_code == 11
    assert "damaged" in result.message
    assert str(tmp_path) not in result.message


@pytest.mark.parametrize("content", _DAMAGED)
def test_a_damaged_approval_file_exits_11(
    tmp_path: Path,
    content: bytes,
    proposer_key_path: Path,
    proposer_cert_path: Path,
) -> None:
    policy_store = PolicyStore(tmp_path / "m.db")
    bundle_store = PromoteBundleStore(tmp_path)
    version = policy_store.put(
        json.dumps(build_policy_predicate(["proposer"], ["approver"]))
    )
    predicate = build_proposal_predicate(
        capsule_id=_CAPSULE,
        capsule_digest_hex="a" * 64,
        target_env="staging",
        justification="A justification long enough for the schema.",
        proposer_subject="proposer",
        policy_version=str(version),
    )
    envelope = sign_promote_envelope(
        json.dumps(predicate).encode(),
        PROPOSAL_PAYLOAD_TYPE,
        proposer_key_path,
        proposer_cert_path,
    )
    proposal_uuid = bundle_store.put_proposal(_CAPSULE, envelope)
    approval = bundle_store.approval_path(_CAPSULE, proposal_uuid)
    approval.parent.mkdir(parents=True, exist_ok=True)
    approval.write_bytes(content)

    result = verify_sod(_CAPSULE, policy_store, bundle_store)

    assert result.passed is False
    assert result.exit_code == 11
    assert "Approval bundle" in result.message


def test_a_directory_in_place_of_a_proposal_is_damaged(tmp_path: Path) -> None:
    (tmp_path / "promote" / _CAPSULE / "proposal" / "p-1.json").mkdir(parents=True)

    with pytest.raises(DamagedBundleError):
        PromoteBundleStore(tmp_path).get_proposal(_CAPSULE, "p-1")


def test_a_damaged_bundle_is_also_no_bundle(tmp_path: Path) -> None:
    """Callers that only ask whether there is a bundle must not count a damaged one."""
    _write_proposal(tmp_path, b"{}")

    with pytest.raises(BundleNotFoundError):
        PromoteBundleStore(tmp_path).get_proposal(_CAPSULE, "p-1")


@pytest.mark.parametrize(
    "content",
    [b"{not json", b"{}", b'{"envelope": "x"}', b'{"envelope": "x", "valid_until": 1}'],
)
def test_a_damaged_bypass_file_does_not_count(tmp_path: Path, content: bytes) -> None:
    path = PromoteBundleStore(tmp_path).bypass_path(_CAPSULE, "b-1")
    path.parent.mkdir(parents=True)
    path.write_bytes(content)

    result = verify_sod(
        _CAPSULE, PolicyStore(tmp_path / "m.db"), PromoteBundleStore(tmp_path)
    )

    assert result.passed is False
    assert result.bypass_used is False
    assert result.exit_code == 9  # the bypass is skipped; there is no proposal


@pytest.mark.parametrize(
    "envelope",
    [
        b"[1]",
        b'{"signatures": "x"}',
        b'{"signatures": {"a": 1}}',
        b'{"signatures": [1]}',
        b'{"payloadType": "T", "signatures": [{}], "payload": 1}',
        b'{"payloadType": "T", "signatures": [{"sig": 1}], "payload": ""}',
        b'{"payloadType": "T", "signatures": [{}], "payload": "a"}',
    ],
)
def test_a_malformed_envelope_raises_envelope_error(envelope: bytes) -> None:
    with pytest.raises(EnvelopeError):
        verify_promote_envelope(
            envelope, "T", trust=PromoteTrust(insecure_self_signed=True)
        )


def test_the_cli_reports_a_damaged_proposal_with_exit_11(tmp_path: Path) -> None:
    from _promote_capsule import make_capsule

    make_capsule(_CAPSULE)
    _write_proposal(tmp_path, b"{not json")

    result = CliRunner().invoke(
        seal_app,
        [
            "verify", _CAPSULE,
            "--db", str(tmp_path / "m.db"),
            "--data-dir", str(tmp_path),
        ],
    )

    assert result.exit_code == 11
    assert isinstance(result.exception, SystemExit)


def test_approve_refuses_a_damaged_proposal(
    tmp_path: Path, approver_key_path: Path, approver_cert_path: Path
) -> None:
    _write_proposal(tmp_path, b"{not json")

    result = CliRunner().invoke(
        seal_app,
        [
            "approve", "p-1",
            "--capsule-id", _CAPSULE,
            "--key", str(approver_key_path),
            "--cert", str(approver_cert_path),
            "--data-dir", str(tmp_path),
        ],
    )

    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert not (tmp_path / "promote" / _CAPSULE / "approval").exists()


def _approve(tmp_path: Path, envelope: bytes, key: Path, cert: Path) -> Result:
    proposal_uuid = PromoteBundleStore(tmp_path).put_proposal(_CAPSULE, envelope)
    return CliRunner().invoke(
        seal_app,
        [
            "approve", proposal_uuid,
            "--capsule-id", _CAPSULE,
            "--key", str(key),
            "--cert", str(cert),
            "--data-dir", str(tmp_path),
            "--insecure-self-signed",
        ],
        input="y\n",
    )


@pytest.mark.parametrize(
    "payload", [b"[]", b"null", b'"text"', b"not json", b"\xff", b"[" * 100_000 + b"]" * 100_000]
)
def test_approve_refuses_a_signed_proposal_that_is_no_json_object(
    tmp_path: Path,
    payload: bytes,
    proposer_key_path: Path,
    proposer_cert_path: Path,
    approver_key_path: Path,
    approver_cert_path: Path,
) -> None:
    envelope = sign_promote_envelope(
        payload, PROPOSAL_PAYLOAD_TYPE, proposer_key_path, proposer_cert_path
    )
    result = _approve(tmp_path, envelope, approver_key_path, approver_cert_path)
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit)
    output = " ".join(result.output.split())
    assert "the signed proposal is not a JSON object. Nothing was approved." in output
    assert not (tmp_path / "promote" / _CAPSULE / "approval").exists()


@pytest.mark.parametrize("extra", ["12345678901234567890", "[" * 3000 + "]" * 3000])
def test_approve_refuses_a_proposal_envelope_that_has_no_digest(
    tmp_path: Path,
    extra: str,
    proposer_key_path: Path,
    proposer_cert_path: Path,
    approver_key_path: Path,
    approver_cert_path: Path,
) -> None:
    envelope = sign_promote_envelope(
        json.dumps({"capsule_id": _CAPSULE}).encode(),
        PROPOSAL_PAYLOAD_TYPE, proposer_key_path, proposer_cert_path,
    )
    changed = envelope[:-1] + b', "extra": ' + extra.encode() + b"}"
    result = _approve(tmp_path, changed, approver_key_path, approver_cert_path)
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit)
    assert "no canonical JSON" in " ".join(result.output.split())
    assert not (tmp_path / "promote" / _CAPSULE / "approval").exists()


def test_approve_shows_the_signed_fields_as_they_were_signed(
    tmp_path: Path,
    proposer_key_path: Path,
    proposer_cert_path: Path,
    approver_key_path: Path,
    approver_cert_path: Path,
) -> None:
    """Markup in a signed field neither hides text from the approver nor ends the command."""
    signed = {
        "capsule_id": _CAPSULE,
        "justification": "hidden[/bold] [red]note",
        "timestamp": ["a\ud800b"],
        "target_environment": "[bold]prod",
    }
    envelope = sign_promote_envelope(
        json.dumps(signed).encode(), PROPOSAL_PAYLOAD_TYPE, proposer_key_path, proposer_cert_path
    )
    result = _approve(tmp_path, envelope, approver_key_path, approver_cert_path)
    assert result.exit_code == 0, (result.output, result.exception)
    assert "justification: hidden[/bold] [red]note" in result.output
    assert "[bold]prod" in result.output


def test_a_damaged_proposal_is_not_skipped_for_another_one(tmp_path: Path) -> None:
    """It may be the newest proposal, so no older one stands in for it."""
    store = PromoteBundleStore(tmp_path)
    _write_proposal(tmp_path, b"{not json")
    (tmp_path / "promote" / _CAPSULE / "proposal" / "p-2.json").write_text(
        json.dumps({"envelope": "{}"}), encoding="utf-8"
    )

    result = verify_sod(_CAPSULE, PolicyStore(tmp_path / "m.db"), store)

    assert result.exit_code == 11
    assert "p-1" in result.message
