"""The time-range bound of ``nova evidence k8s-audit`` and the stored derived statement."""

from __future__ import annotations

import base64
import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.evidence.k8s_audit import (
    derive_k8s_audit_evidence,
    verify_k8s_audit_evidence,
)
from novafabric.evidence.signing import LocalSigner, generate_keypair

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "k8s_audit"
STATEMENT = FIXTURES / "statement.intoto.json"
PUBKEY = FIXTURES / "signer.pub"
EARLY = "11111111-1111-4111-8111-111111111111"
LATE = "33333333-3333-4333-8333-333333333333"

runner = CliRunner()


@pytest.fixture()
def signer(tmp_path: Path) -> LocalSigner:
    return LocalSigner(generate_keypair(tmp_path / "keys")[0])


def _event(audit_id: str, received: str | None) -> dict[str, Any]:
    event: dict[str, Any] = {
        "apiVersion": "audit.k8s.io/v1",
        "kind": "Event",
        "auditID": audit_id,
        "stage": "ResponseComplete",
        "verb": "get",
        "user": {"username": "system:serviceaccount:agents:worker"},
        "objectRef": {"resource": "configmaps", "namespace": "agents", "name": "settings"},
        "responseStatus": {"code": 200},
    }
    if received is not None:
        event["requestReceivedTimestamp"] = received
    return event


def _log(tmp_path: Path, *events: dict[str, Any]) -> Path:
    path = tmp_path / "audit.jsonl"
    path.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
    return path


def _two(tmp_path: Path) -> Path:
    return _log(
        tmp_path,
        _event(EARLY, "2026-01-01T00:00:00.000000Z"),
        _event(LATE, "2026-01-02T00:00:00.000000Z"),
    )


def _predicate(envelope: dict[str, Any]) -> dict[str, Any]:
    predicate: dict[str, Any] = json.loads(base64.b64decode(envelope["payload"]))["predicate"]
    return predicate


def _derive(signer: LocalSigner, audit: Path, **bounds: str) -> dict[str, Any]:
    return derive_k8s_audit_evidence(audit, namespaces=["agents"], signer=signer, **bounds)


@pytest.mark.parametrize(
    ("bounds", "kept"),
    [
        ({"since": "2026-01-02T00:00:00Z"}, [LATE]),  # the lower bound is inside
        ({"until": "2026-01-02T00:00:00Z"}, [EARLY]),  # the upper bound is not
        ({"since": "2026-01-01T00:00:00Z", "until": "2026-01-03T00:00:00Z"}, [EARLY, LATE]),
        ({"since": "2026-01-02T01:00:00+01:00"}, [LATE]),  # the same instant, another zone
        ({"since": "2026-01-02T00:00:00"}, [LATE]),  # no zone is UTC, as `audit-log export`
    ],
)
def test_only_events_in_the_range_are_copied(
    tmp_path: Path, signer: LocalSigner, bounds: dict[str, str], kept: list[str]
) -> None:
    audit = _two(tmp_path)
    envelope = _derive(signer, audit, **bounds)
    predicate = _predicate(envelope)

    assert [r["audit_id"] for r in predicate["records"]] == kept
    assert predicate["coverage"]["out_of_range_events"] == 2 - len(kept)
    assert predicate["coverage"]["undated_events"] == 0
    result = verify_k8s_audit_evidence(
        envelope, trusted_public_key_pem=signer.public_pem, audit_log=audit
    )
    assert (result.status, result.reasons) == ("PASS", [])


def test_the_bounds_are_stated_in_utc(tmp_path: Path, signer: LocalSigner) -> None:
    predicate = _predicate(
        _derive(signer, _two(tmp_path), since="2026-01-01T01:00:00+01:00")
    )
    assert predicate["since"] == "2026-01-01T00:00:00+00:00"
    assert predicate["until"] is None


@pytest.mark.parametrize("received", [None, "yesterday"])
def test_an_event_without_a_usable_time_is_not_copied_into_a_range(
    tmp_path: Path, signer: LocalSigner, received: str | None
) -> None:
    audit = _log(tmp_path, _event(EARLY, received), _event(LATE, "2026-01-02T00:00:00Z"))
    predicate = _predicate(_derive(signer, audit, since="2026-01-01T00:00:00Z"))

    assert [r["audit_id"] for r in predicate["records"]] == [LATE]
    assert predicate["coverage"]["undated_events"] == 1
    assert (predicate["status"], predicate["reasons"]) == ("UNKNOWN", ["undated_events"])


def test_a_range_with_nothing_in_it_is_unknown(tmp_path: Path, signer: LocalSigner) -> None:
    predicate = _predicate(_derive(signer, _two(tmp_path), since="2027-01-01T00:00:00Z"))
    assert predicate["records"] == []
    assert (predicate["status"], predicate["reasons"]) == ("UNKNOWN", ["no_records_in_scope"])


def test_without_a_bound_the_statement_has_no_new_field(
    tmp_path: Path, signer: LocalSigner
) -> None:
    """An earlier release, which refuses an unknown field, still verifies it."""
    predicate = _predicate(_derive(signer, _two(tmp_path)))
    assert "since" not in predicate
    assert "until" not in predicate
    assert "out_of_range_events" not in predicate["coverage"]
    assert "undated_events" not in predicate["coverage"]


@pytest.mark.parametrize(
    "bounds",
    [
        {"since": "not a time"},
        {"until": ""},
        {"since": "2026-01-02T00:00:00Z", "until": "2026-01-02T00:00:00Z"},
        {"since": "2026-01-03T00:00:00Z", "until": "2026-01-02T00:00:00Z"},
    ],
)
def test_an_unusable_range_derives_nothing(
    tmp_path: Path, signer: LocalSigner, bounds: dict[str, str]
) -> None:
    with pytest.raises(ValueError, match="since|until"):
        _derive(signer, _two(tmp_path), **bounds)


def test_a_bound_changed_after_signing_is_invalid(tmp_path: Path, signer: LocalSigner) -> None:
    audit = _two(tmp_path)
    envelope = _derive(signer, audit, since="2026-01-02T00:00:00Z")
    statement = json.loads(base64.b64decode(envelope["payload"]))
    statement["predicate"]["since"] = "2026-01-01T00:00:00+00:00"
    envelope["payload"] = base64.b64encode(json.dumps(statement).encode()).decode()

    result = verify_k8s_audit_evidence(
        envelope, trusted_public_key_pem=signer.public_pem, audit_log=audit
    )

    assert result.status == "INVALID"


def test_the_cli_takes_the_range_and_refuses_an_unusable_one(tmp_path: Path) -> None:
    private, _public = generate_keypair(tmp_path / "keys")
    audit, output = _two(tmp_path), tmp_path / "statement.json"
    base = [
        "evidence", "k8s-audit", "import", "--audit", str(audit), "--namespace", "agents",
        "--key", str(private), "-o", str(output),
    ]  # fmt: skip

    refused = runner.invoke(app, [*base, "--since", "soon"])
    assert refused.exit_code == 2, refused.output
    assert not output.exists()

    result = runner.invoke(
        app, [*base, "--since", "2026-01-02T00:00:00Z", "--until", "2026-01-03T00:00:00Z"]
    )
    assert result.exit_code == 0, result.output
    predicate = _predicate(json.loads(output.read_text()))
    assert [r["audit_id"] for r in predicate["records"]] == [LATE]


# -- the stored statement ---------------------------------------------------------


def _stored() -> dict[str, Any]:
    envelope: dict[str, Any] = json.loads(STATEMENT.read_text(encoding="utf-8"))
    return envelope


def test_the_stored_statement_still_verifies() -> None:
    """A statement signed once stays verifiable against the stored sources."""
    result = verify_k8s_audit_evidence(
        _stored(),
        trusted_public_key_pem=PUBKEY.read_bytes(),
        audit_log=FIXTURES / "audit.jsonl",
        otlp_trace=FIXTURES / "otlp.json",
    )
    assert (result.status, result.reasons) == ("PASS", [])


def test_the_stored_statement_says_who_signed_and_who_did_not() -> None:
    predicate = _predicate(_stored())
    assert predicate["producer_signature"] == "none"
    assert predicate["signed_by"] == "ingester_after_collection"
    (record,) = predicate["records"]
    assert (record["audit_id"], record["source_lines"]) == (EARLY, [1, 2])


def test_the_stored_statement_is_invalid_for_a_changed_source_or_signer(
    tmp_path: Path, signer: LocalSigner
) -> None:
    changed = tmp_path / "audit.jsonl"
    shutil.copy(FIXTURES / "audit.jsonl", changed)
    changed.write_bytes(changed.read_bytes().replace(b'"allow"', b'"other"', 1))

    by_source = verify_k8s_audit_evidence(
        _stored(),
        trusted_public_key_pem=PUBKEY.read_bytes(),
        audit_log=changed,
        otlp_trace=FIXTURES / "otlp.json",
    )
    by_signer = verify_k8s_audit_evidence(
        _stored(),
        trusted_public_key_pem=signer.public_pem,
        audit_log=FIXTURES / "audit.jsonl",
        otlp_trace=FIXTURES / "otlp.json",
    )

    assert (by_source.status, by_source.reasons) == ("INVALID", ["source_digest_mismatch"])
    assert (by_signer.status, by_signer.reasons) == (
        "INVALID",
        ["signature_or_statement_invalid"],
    )
