"""Derived evidence from an exported Kubernetes audit log (synthetic sources only)."""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
from typing import Any

import pytest

from novafabric.evidence.k8s_audit import (
    K8sAuditSourceError,
    derive_k8s_audit_evidence,
    verify_k8s_audit_evidence,
)
from novafabric.evidence.signing import LocalSigner, generate_keypair

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "k8s_audit"
FIRST = "11111111-1111-4111-8111-111111111111"


@pytest.fixture()
def signer(tmp_path: Path) -> LocalSigner:
    return LocalSigner(generate_keypair(tmp_path / "keys")[0])


def _lines() -> list[dict[str, Any]]:
    text = (FIXTURES / "audit.jsonl").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines()]


def _write(tmp_path: Path, events: list[dict[str, Any]], tail: str = "") -> Path:
    path = tmp_path / "audit.jsonl"
    path.write_text("".join(json.dumps(e) + "\n" for e in events) + tail, encoding="utf-8")
    return path


def _derive(signer: LocalSigner, audit: Path, **kwargs: Any) -> dict[str, Any]:
    kwargs.setdefault("namespaces", ["agents"])
    return derive_k8s_audit_evidence(audit, signer=signer, **kwargs)


def _predicate(envelope: dict[str, Any]) -> dict[str, Any]:
    predicate: dict[str, Any] = json.loads(base64.b64decode(envelope["payload"]))["predicate"]
    return predicate


def test_positive_derivation_verifies_and_links_by_audit_id(signer: LocalSigner) -> None:
    audit, otlp = FIXTURES / "audit.jsonl", FIXTURES / "otlp.json"
    envelope = _derive(signer, audit, otlp_trace=otlp)
    predicate = _predicate(envelope)
    (record,) = predicate["records"]
    assert record["audit_id"] == FIRST
    assert record["authorization_decision"] == "allow"
    assert record["source_lines"] == [1, 2]
    assert record["spans"][0]["link_attribute"] == "http.response.header.audit-id"
    assert predicate["coverage"]["out_of_scope_events"] == 1
    assert predicate["producer_signature"] == "none"
    assert predicate["signed_by"] == "ingester_after_collection"
    assert predicate["collected_at"] is None
    result = verify_k8s_audit_evidence(
        envelope, trusted_public_key_pem=signer.public_pem, audit_log=audit, otlp_trace=otlp
    )
    assert (result.status, result.reasons) == ("PASS", [])


def test_bodies_addresses_and_other_namespaces_never_enter(signer: LocalSigner) -> None:
    payload = json.dumps(_predicate(_derive(signer, FIXTURES / "audit.jsonl")))
    for absent in ("SYNTHETIC-BODY", "192.0.2.10", "synthetic-agent", "secrets", "requestURI"):
        assert absent not in payload


def test_missing_values_stay_null(tmp_path: Path, signer: LocalSigner) -> None:
    event = _lines()[1]
    del event["user"], event["annotations"]
    (record,) = _predicate(_derive(signer, _write(tmp_path, [event])))["records"]
    assert record["user"] is None
    assert record["authorization_decision"] is None


@pytest.mark.parametrize(
    ("mutate", "tail", "status", "reason"),
    [
        (lambda e: e, "not json\n", "UNKNOWN", "invalid_events"),
        (lambda e: e, '{"apiVersion": "audit.k8s', "UNKNOWN", "truncated_tail"),
        (lambda e: [*e, e[1]], "", "UNKNOWN", "duplicate_events"),
        (lambda e: [e[0], e[2]], "", "UNKNOWN", "incomplete_records"),
        (lambda e: [e[2]], "", "UNKNOWN", "no_records_in_scope"),
        (lambda e: [*e, {**e[1], "verb": "delete"}], "", "INVALID", "conflicting_events"),
        (lambda e: [{**e[0], "verb": "delete"}, e[1]], "", "INVALID", "conflicting_events"),
    ],
    ids=["bad-line", "truncated", "duplicate", "partial", "scope", "replayed", "stages"],
)
def test_defective_sources_never_pass(
    tmp_path: Path, signer: LocalSigner, mutate: Any, tail: str, status: str, reason: str
) -> None:
    audit = _write(tmp_path, mutate(_lines()), tail)
    envelope = _derive(signer, audit)
    result = verify_k8s_audit_evidence(
        envelope, trusted_public_key_pem=signer.public_pem, audit_log=audit
    )
    assert result.status == status
    assert reason in result.reasons


def test_a_span_naming_an_absent_event_is_a_gap(tmp_path: Path, signer: LocalSigner) -> None:
    audit = _write(tmp_path, [{**_lines()[1], "auditID": "another"}])
    predicate = _predicate(_derive(signer, audit, otlp_trace=FIXTURES / "otlp.json"))
    assert predicate["status"] == "UNKNOWN"
    assert predicate["coverage"]["spans_unmatched"] == 1
    assert predicate["records"][0]["spans"] == []


def test_swapped_signer_and_tampered_payload_are_invalid(
    tmp_path: Path, signer: LocalSigner
) -> None:
    audit = FIXTURES / "audit.jsonl"
    envelope = _derive(signer, audit)
    other = LocalSigner(generate_keypair(tmp_path / "other")[0])
    swapped = verify_k8s_audit_evidence(
        envelope, trusted_public_key_pem=other.public_pem, audit_log=audit
    )
    forged = {**envelope, "payload": base64.b64encode(b"{}").decode()}
    tampered = verify_k8s_audit_evidence(
        forged, trusted_public_key_pem=signer.public_pem, audit_log=audit
    )
    assert swapped.status == tampered.status == "INVALID"


@pytest.mark.parametrize("envelope", [{}, {"payloadType": "x", "signatures": []}])
def test_a_malformed_envelope_is_invalid(signer: LocalSigner, envelope: dict[str, Any]) -> None:
    result = verify_k8s_audit_evidence(envelope, trusted_public_key_pem=signer.public_pem)
    assert result.status == "INVALID"


def test_what_cannot_be_checked_is_unknown(tmp_path: Path, signer: LocalSigner) -> None:
    audit = FIXTURES / "audit.jsonl"
    envelope = _derive(signer, audit, otlp_trace=FIXTURES / "otlp.json")
    pem = signer.public_pem
    for result in (
        verify_k8s_audit_evidence(envelope, trusted_public_key_pem=None, audit_log=audit),
        verify_k8s_audit_evidence(envelope, trusted_public_key_pem=pem),
        verify_k8s_audit_evidence(envelope, trusted_public_key_pem=pem, audit_log=audit),
        verify_k8s_audit_evidence(
            envelope,
            trusted_public_key_pem=pem,
            audit_log=tmp_path / "gone",
            otlp_trace=FIXTURES / "otlp.json",
        ),
    ):
        assert result.status == "UNKNOWN"


def test_a_changed_source_is_invalid(tmp_path: Path, signer: LocalSigner) -> None:
    audit = _write(tmp_path, _lines())
    envelope = _derive(signer, audit)
    _write(tmp_path, _lines()[:2])
    result = verify_k8s_audit_evidence(
        envelope, trusted_public_key_pem=signer.public_pem, audit_log=audit
    )
    assert result.reasons == ["source_digest_mismatch"]


def test_a_missing_or_special_source_is_an_error(tmp_path: Path, signer: LocalSigner) -> None:
    with pytest.raises(K8sAuditSourceError):
        _derive(signer, tmp_path / "absent")
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    with pytest.raises(K8sAuditSourceError):
        _derive(signer, fifo)


def test_size_limit_and_empty_scope_are_refused(
    monkeypatch: pytest.MonkeyPatch, signer: LocalSigner
) -> None:
    with pytest.raises(ValueError):
        _derive(signer, FIXTURES / "audit.jsonl", namespaces=[])
    monkeypatch.setattr("novafabric.evidence.k8s_audit.MAX_AUDIT_BYTES", 10)
    with pytest.raises(K8sAuditSourceError):
        _derive(signer, FIXTURES / "audit.jsonl")
