"""Review cases: the derived audit statement next to a signature over the raw export.

A reviewer can also sign the exported files and check that signature. Each case says what that
check answers and what the statement answers, so the difference is stated and kept honest,
including the cases that neither of them judges: a removal no span names, a principal other than
the expected one, and an approval that fits more than one request. All data is made up.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import load_pem_public_key

from novafabric.evidence.k8s_audit import (
    derive_k8s_audit_evidence,
    verify_k8s_audit_evidence,
)
from novafabric.evidence.signing import LocalSigner, generate_keypair

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "k8s_audit"
OTHER_ID = "33333333-3333-4333-8333-333333333333"
OTHER_USER = "system:serviceaccount:agents:another"

Events = list[dict[str, Any]]


def _fixture_events() -> Events:
    text = (FIXTURES / "audit.jsonl").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines()]


def _second_request(events: Events) -> dict[str, Any]:
    """One more finished request in scope, which no span names."""
    return {**events[1], "auditID": OTHER_ID}


def _refused(events: Events) -> Events:
    refusal = {
        "responseStatus": {"code": 403},
        "annotations": {"authorization.k8s.io/decision": "forbid"},
    }
    return [events[0], {**events[1], **refusal}, events[2]]


def _moved_to_another_namespace(events: Events) -> Events:
    moved = [{**e, "objectRef": {**e["objectRef"], "namespace": "other"}} for e in events[:2]]
    return [*moved, events[2], _second_request(events)]


def _by_another_principal(events: Events) -> Events:
    other = {"user": {"username": OTHER_USER}}
    return [*({**e, **other} for e in events[:2]), events[2]]


def _two_writes_one_approval(events: Events) -> Events:
    """Two writes to one object. An approval kept elsewhere would fit either of them."""
    writes = [{**e, "verb": "patch"} for e in events[:2]]
    return [*writes, events[2], {**writes[1], "auditID": OTHER_ID}]


def _in_an_unsupported_version(events: Events) -> Events:
    return [{**e, "apiVersion": "audit.k8s.io/v1beta1"} for e in events]


@dataclass(frozen=True)
class Case:
    name: str
    #: What the export holds when it is signed, derived from the fixture's three events.
    before_signing: Callable[[Events], Events]
    status: str
    reason: str | None
    tail: str = ""
    with_trace: bool = True
    after_signing: str = ""
    another_signer: bool = False
    #: What a signature over the raw files answers.
    raw_signature_holds: bool = True


CASES = [
    Case("allowed-read", lambda e: e, "PASS", None),
    Case("refused-read", _refused, "PASS", None),
    Case("request-without-a-final-stage", lambda e: [e[0], e[2]], "UNKNOWN", "incomplete_records"),
    Case("export-cut-off", lambda e: e, "UNKNOWN", "truncated_tail", tail='{"apiVersion": "au'),
    Case(
        "request-removed-but-traced",
        lambda e: [e[2], _second_request(e)],
        "UNKNOWN",
        "spans_unmatched",
    ),
    Case(
        "request-removed-and-not-traced",
        lambda e: [e[2], _second_request(e)],
        "PASS",
        None,
        with_trace=False,
    ),
    Case(
        "two-records-contradict",
        lambda e: [*e, {**e[1], "verb": "delete"}],
        "INVALID",
        "conflicting_events",
    ),
    Case(
        "request-moved-to-another-namespace",
        _moved_to_another_namespace,
        "UNKNOWN",
        "spans_unmatched",
    ),
    Case(
        "edited-after-signing",
        lambda e: e,
        "INVALID",
        "source_digest_mismatch",
        after_signing="\n",
        raw_signature_holds=False,
    ),
    Case(
        "signed-by-another-key",
        lambda e: e,
        "INVALID",
        "signature_or_statement_invalid",
        another_signer=True,
        raw_signature_holds=False,
    ),
    # Neither check knows which principal was expected: the reviewer has to read the record.
    Case("made-by-another-principal", _by_another_principal, "PASS", None),
    Case("unsupported-source-version", _in_an_unsupported_version, "UNKNOWN", "invalid_events"),
    # No approval is judged: both writes are listed and nothing says which one was approved.
    Case("approval-fits-two-requests", _two_writes_one_approval, "PASS", None),
]


def _raw_signature_holds(public_pem: bytes, signatures: dict[Path, bytes]) -> bool:
    key = load_pem_public_key(public_pem)
    assert isinstance(key, Ed25519PublicKey)
    try:
        for path, signature in signatures.items():
            key.verify(signature, path.read_bytes())
    except InvalidSignature:
        return False
    return True


@pytest.mark.parametrize("case", CASES, ids=[case.name for case in CASES])
def test_statement_and_raw_signature_answer_as_stated(tmp_path: Path, case: Case) -> None:
    signer = LocalSigner(generate_keypair(tmp_path / "keys")[0])
    trusted = signer
    if case.another_signer:
        trusted = LocalSigner(generate_keypair(tmp_path / "other-keys")[0])
    audit = tmp_path / "audit.jsonl"
    events = case.before_signing(_fixture_events())
    audit.write_text("".join(json.dumps(e) + "\n" for e in events) + case.tail, encoding="utf-8")
    trace = FIXTURES / "otlp.json" if case.with_trace else None

    envelope = derive_k8s_audit_evidence(
        audit, namespaces=["agents"], otlp_trace=trace, signer=signer
    )
    signed = [audit] if trace is None else [audit, trace]
    signatures = {path: signer.sign(path.read_bytes()) for path in signed}
    with audit.open("a", encoding="utf-8") as handle:
        handle.write(case.after_signing)

    result = verify_k8s_audit_evidence(
        envelope, trusted_public_key_pem=trusted.public_pem, audit_log=audit, otlp_trace=trace
    )

    assert result.status == case.status, result.reasons
    if case.reason is None:
        assert result.reasons == []
    else:
        assert case.reason in result.reasons
    assert _raw_signature_holds(trusted.public_pem, signatures) is case.raw_signature_holds


def test_a_refusal_is_a_recorded_decision_not_a_failed_check(tmp_path: Path) -> None:
    signer = LocalSigner(generate_keypair(tmp_path / "keys")[0])
    audit = tmp_path / "audit.jsonl"
    audit.write_text(
        "".join(json.dumps(e) + "\n" for e in _refused(_fixture_events())), encoding="utf-8"
    )

    envelope = derive_k8s_audit_evidence(audit, namespaces=["agents"], signer=signer)

    (record,) = json.loads(base64.b64decode(envelope["payload"]))["predicate"]["records"]
    assert (record["authorization_decision"], record["response_code"]) == ("forbid", 403)


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (_by_another_principal, [("get", OTHER_USER)]),
        (
            _two_writes_one_approval,
            [("patch", "system:serviceaccount:agents:worker")] * 2,
        ),
    ],
    ids=["another-principal", "two-writes"],
)
def test_the_records_hold_what_the_reviewer_has_to_judge(
    tmp_path: Path, change: Callable[[Events], Events], expected: list[tuple[str, str]]
) -> None:
    signer = LocalSigner(generate_keypair(tmp_path / "keys")[0])
    audit = tmp_path / "audit.jsonl"
    audit.write_text(
        "".join(json.dumps(e) + "\n" for e in change(_fixture_events())), encoding="utf-8"
    )

    envelope = derive_k8s_audit_evidence(audit, namespaces=["agents"], signer=signer)

    records = json.loads(base64.b64decode(envelope["payload"]))["predicate"]["records"]
    assert [(r["verb"], r["user"]) for r in records] == expected
