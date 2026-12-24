"""``nova export-model-independence`` names the trust-root route it actually has.

With no promote trust root configured, ``verify_sod`` fails with advice written for
``nova seal verify``: "Pass --ca-bundle <pem> … --insecure-self-signed". This command
has neither flag, so the record's reason told the reader to use options that do not
exist here. It now names the ``NOVAFABRIC_PROMOTE_*`` variables only (decision A80:
reword, no new flags).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.export_model_independence import (
    _no_trust_root_hint,
    _with_this_commands_trust_hint,
)
from novafabric.cli.main import app
from novafabric.compliance.export.finance.model_independence import MakerCheckerRecord

runner = CliRunner()
_KEYS = Path(__file__).parent.parent / "fixtures" / "promote" / "keys"


def _store_proposal(seal: Path, capsule_id: str) -> None:
    from novafabric.promote.bundle_store import PromoteBundleStore
    from novafabric.promote.predicates import (
        PROPOSAL_PAYLOAD_TYPE,
        build_proposal_predicate,
        sign_promote_envelope,
    )

    seal.mkdir(parents=True, exist_ok=True)
    proposal = sign_promote_envelope(
        json.dumps(build_proposal_predicate(
            capsule_id, "0" * 64, "staging",
            "A justification long enough for the schema.", "proposer", "1",
        )).encode(),
        PROPOSAL_PAYLOAD_TYPE, _KEYS / "proposer.pem", _KEYS / "proposer_cert.pem",
    )
    PromoteBundleStore(seal).put_proposal(capsule_id, proposal)


def _run(tmp_path: Path, capsule_id: str) -> dict[str, object]:
    (tmp_path / "seal" / "m.db").touch()  # a named --policy-db must exist; empty is valid
    result = runner.invoke(app, [
        "export-model-independence", "--model", "scorer",
        "--db", str(tmp_path / "absent.db"),
        "--data-dir", str(tmp_path / "seal"),
        "--policy-db", str(tmp_path / "seal" / "m.db"),
        "--capsule-id", capsule_id, "--json",
    ])
    assert result.exception is None or isinstance(result.exception, SystemExit), result.output
    assert result.exit_code == 0, result.output
    payload: dict[str, object] = json.loads(result.output)
    return payload


def _seal_record(payload: dict[str, object]) -> dict[str, object]:
    records = payload["records"]
    assert isinstance(records, list)
    seal = [r for r in records if str(r["record"]["record_ref"]).startswith("seal://")]
    assert len(seal) == 1, records
    record: dict[str, object] = seal[0]
    return record


def test_no_trust_root_reason_names_the_environment_variables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("NOVAFABRIC_PROMOTE_CA_BUNDLE", raising=False)
    monkeypatch.delenv("NOVAFABRIC_PROMOTE_INSECURE_SELF_SIGNED", raising=False)
    _store_proposal(tmp_path / "seal", "cap-trust")

    record = _seal_record(_run(tmp_path, "cap-trust"))
    failure = str(record["record"]["verification_failure"])  # type: ignore[index]
    assert "NOVAFABRIC_PROMOTE_CA_BUNDLE=<pem>" in failure
    assert "NOVAFABRIC_PROMOTE_INSECURE_SELF_SIGNED=1" in failure
    assert "--ca-bundle" not in failure
    assert "--insecure-self-signed" not in failure
    assert record["status"] == "missing"
    assert "--ca-bundle" not in str(record["reason"])


def test_an_unreadable_ca_bundle_keeps_the_verifiers_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    missing = tmp_path / "no-such-ca.pem"
    monkeypatch.setenv("NOVAFABRIC_PROMOTE_CA_BUNDLE", str(missing))
    _store_proposal(tmp_path / "seal", "cap-ca")

    failure = str(
        _seal_record(_run(tmp_path, "cap-ca"))["record"]["verification_failure"]  # type: ignore[index]
    )
    assert "promote CA bundle" in failure
    assert _no_trust_root_hint() not in failure


def _record(failure: str | None) -> MakerCheckerRecord:
    return MakerCheckerRecord(
        source="seal_promote_bundle", record_ref="seal://promote/c/p", subject="c",
        state="unverified", verification_failure=failure,
    )


def test_other_failure_reasons_are_left_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NOVAFABRIC_PROMOTE_CA_BUNDLE", raising=False)
    monkeypatch.delenv("NOVAFABRIC_PROMOTE_INSECURE_SELF_SIGNED", raising=False)
    kept = [_record("proposal_digest mismatch"), _record(None)]
    assert _with_this_commands_trust_hint(kept) == kept


def test_nothing_is_rewritten_when_a_trust_root_is_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from novafabric.promote.predicates import _NO_TRUST_ROOT

    monkeypatch.setenv("NOVAFABRIC_PROMOTE_INSECURE_SELF_SIGNED", "1")
    records = [_record(_NO_TRUST_ROOT)]
    assert _with_this_commands_trust_hint(records) == records


def test_the_verifiers_advice_is_replaced_inside_a_longer_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from novafabric.promote.predicates import _NO_TRUST_ROOT

    monkeypatch.delenv("NOVAFABRIC_PROMOTE_CA_BUNDLE", raising=False)
    monkeypatch.delenv("NOVAFABRIC_PROMOTE_INSECURE_SELF_SIGNED", raising=False)
    [rewritten] = _with_this_commands_trust_hint(
        [_record(f"proposal signature invalid: {_NO_TRUST_ROOT}")]
    )
    assert rewritten.verification_failure == (
        f"proposal signature invalid: {_no_trust_root_hint()}"
    )
