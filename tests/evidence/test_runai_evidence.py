"""Derived evidence from exported Run:ai records (synthetic sources only)."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.evidence.runai import (
    RunAISourceError,
    derive_runai_evidence,
    verify_runai_evidence,
)
from novafabric.evidence.signing import LocalSigner, generate_keypair

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "runai"
WORKLOADS = FIXTURES / "workloads.json"
AUDIT = FIXTURES / "audit.json"
CLUSTER = "c1111111-1111-4111-8111-111111111111"
WORKLOAD = "a1111111-1111-4111-8111-111111111111"
SCOPE = {
    "source_version": "3.0",
    "cluster_id": CLUSTER,
    "project_id": "4001",
    "workload_id": WORKLOAD,
    "audit_entity_type": "workload",
}


@pytest.fixture()
def key(tmp_path: Path) -> Path:
    return generate_keypair(tmp_path / "keys")[0]


@pytest.fixture()
def signer(key: Path) -> LocalSigner:
    return LocalSigner(key)


def _rows(path: Path, name: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = json.loads(path.read_text(encoding="utf-8"))[name]
    return rows


def _save(tmp_path: Path, name: str, rows: list[Any], **extra: Any) -> Path:
    path = tmp_path / f"{name}.json"
    path.write_text(json.dumps({name: rows, **extra}), encoding="utf-8")
    return path


def _derive(
    signer: LocalSigner, workloads: Path = WORKLOADS, audit: Path = AUDIT, **scope: str
) -> dict[str, Any]:
    return derive_runai_evidence(workloads, audit, signer=signer, **{**SCOPE, **scope})


def _predicate(envelope: dict[str, Any]) -> dict[str, Any]:
    predicate: dict[str, Any] = json.loads(base64.b64decode(envelope["payload"]))["predicate"]
    return predicate


def test_golden_fixture_links_one_workload_and_verifies(signer: LocalSigner) -> None:
    envelope = _derive(signer)
    predicate = _predicate(envelope)

    assert predicate["workload"]["workload_id"] == WORKLOAD
    assert [r["audit_id"] for r in predicate["audit_records"]] == ["evt-1"]
    coverage = predicate["coverage"]
    assert (coverage["workload_rows"], coverage["workload_other_id"]) == (3, 2)
    assert (coverage["audit_rows"], coverage["audit_linked"]) == (2, 1)
    assert coverage["audit_other_entity"] == 1
    result = verify_runai_evidence(
        envelope,
        trusted_public_key_pem=signer.public_pem,
        workload_export=WORKLOADS,
        audit_export=AUDIT,
    )
    assert (result.status, result.reasons) == ("PASS", [])


def test_only_allow_listed_fields_enter_the_statement(signer: LocalSigner) -> None:
    assert "CANARY" in WORKLOADS.read_text() and "CANARY" in AUDIT.read_text()
    text = json.dumps(_predicate(_derive(signer)))
    assert "CANARY" not in text
    assert "192.0.2.10" not in text


def test_invalid_fixture_with_contradicting_records_is_invalid(signer: LocalSigner) -> None:
    predicate = _predicate(_derive(signer, audit=FIXTURES / "audit-conflicting.json"))
    assert predicate["status"] == "INVALID"
    assert predicate["coverage"]["audit_conflicting"] == 2
    assert predicate["audit_records"] == []


@pytest.mark.parametrize(
    ("change", "counter"),
    [
        ({"entity_id": "a9999999-9999-4999-8999-999999999999"}, "audit_other_entity"),
        ({"entity_type": "project"}, "audit_other_entity"),
        ({"tenant_id": "2002"}, "audit_scope_unresolved"),
        ({"cluster_id": "c2222222-2222-4222-8222-222222222222"}, "audit_scope_unresolved"),
        ({"cluster_id": None}, "audit_scope_unresolved"),
        ({"entity_id": None}, "audit_name_only"),
        ({"subject": None}, "audit_invalid"),
    ],
)
def test_no_false_association(
    signer: LocalSigner, tmp_path: Path, change: dict[str, Any], counter: str
) -> None:
    row = {**_rows(AUDIT, "audit_logs")[0], **change}
    predicate = _predicate(_derive(signer, audit=_save(tmp_path, "audit_logs", [row])))

    assert predicate["audit_records"] == []
    assert predicate["coverage"][counter] == 1
    assert predicate["status"] == "UNKNOWN"


@pytest.mark.parametrize(
    "scope",
    [
        {"workload_id": "a9999999-9999-4999-8999-999999999999"},
        {"cluster_id": "c9999999-9999-4999-8999-999999999999"},
        {"project_id": "9999"},
    ],
)
def test_workload_outside_the_stated_scope_is_unknown(
    signer: LocalSigner, scope: dict[str, str]
) -> None:
    predicate = _predicate(_derive(signer, **scope))
    assert predicate["workload"] is None
    assert predicate["audit_records"] == []
    assert predicate["status"] == "UNKNOWN"
    assert "workload_not_found" in predicate["reasons"]


def test_duplicates_partial_export_and_conflicting_workload_states(
    signer: LocalSigner, tmp_path: Path
) -> None:
    event = _rows(AUDIT, "audit_logs")[0]
    repeated = _save(tmp_path, "audit_logs", [event, event], total=5)
    predicate = _predicate(_derive(signer, audit=repeated))
    assert predicate["status"] == "UNKNOWN"
    assert predicate["reasons"] == ["audit_duplicate", "audit_partial_export"]
    assert len(predicate["audit_records"]) == 1

    row = _rows(WORKLOADS, "workloads")[0]
    states = _save(tmp_path, "workloads", [row, {**row, "phase": "Failed"}])
    predicate = _predicate(_derive(signer, workloads=states))
    assert predicate["status"] == "INVALID"
    assert predicate["workload"] is None
    assert predicate["audit_records"] == []


def test_empty_exports_are_unknown(signer: LocalSigner, tmp_path: Path) -> None:
    predicate = _predicate(
        _derive(
            signer,
            workloads=_save(tmp_path, "workloads", []),
            audit=_save(tmp_path, "audit_logs", []),
        )
    )
    assert predicate["status"] == "UNKNOWN"
    assert predicate["reasons"] == ["workload_not_found", "no_audit_records_linked"]


@pytest.mark.parametrize(
    "content",
    [
        "not json",
        "[]",
        '{"items": []}',
        '{"workloads": {}}',
        '{"workloads": [], "workloads": []}',
        '{"workloads": [' + "[" * 2000 + "]" * 2000 + "]}",
    ],
)
def test_malformed_export_is_refused(signer: LocalSigner, tmp_path: Path, content: str) -> None:
    path = tmp_path / "workloads.json"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(RunAISourceError):
        _derive(signer, workloads=path)


def test_limits_and_unsupported_version_are_refused(
    signer: LocalSigner, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(RunAISourceError, match="unsupported source version"):
        _derive(signer, source_version="2.19")
    with pytest.raises(RunAISourceError, match="non-empty"):
        _derive(signer, workload_id="")
    monkeypatch.setattr("novafabric.evidence.runai.MAX_RECORDS", 1)
    with pytest.raises(RunAISourceError, match="more than 1 records"):
        _derive(signer)
    monkeypatch.setattr("novafabric.evidence.runai.MAX_SOURCE_BYTES", 10)
    with pytest.raises(RunAISourceError, match="larger than 10 bytes"):
        _derive(signer)


def test_verification_fails_closed(signer: LocalSigner, tmp_path: Path) -> None:
    envelope = _derive(signer)
    pem = signer.public_pem
    other = LocalSigner(generate_keypair(tmp_path / "other")[0]).public_pem
    changed = _save(tmp_path, "audit_logs", _rows(AUDIT, "audit_logs")[:1])
    edited = dict(envelope)
    statement = json.loads(base64.b64decode(envelope["payload"]))
    statement["predicate"]["workload"]["phase"] = "Running"
    edited["payload"] = base64.b64encode(json.dumps(statement).encode()).decode()

    def check(env: dict[str, Any], key_pem: bytes | None, audit: Path | None) -> str:
        return verify_runai_evidence(
            env, trusted_public_key_pem=key_pem, workload_export=WORKLOADS, audit_export=audit
        ).status

    assert check(envelope, None, AUDIT) == "UNKNOWN"
    assert check(envelope, pem, None) == "UNKNOWN"
    assert check(envelope, pem, tmp_path / "absent.json") == "UNKNOWN"
    assert check(envelope, other, AUDIT) == "INVALID"
    assert check(envelope, pem, changed) == "INVALID"
    assert check(edited, pem, AUDIT) == "INVALID"
    assert check({}, pem, AUDIT) == "INVALID"


def _import_args(key: Path, output: Path, **overrides: str) -> list[str]:
    options = {
        "--workloads": str(WORKLOADS),
        "--audit": str(AUDIT),
        "--source-version": "3.0",
        "--cluster-id": CLUSTER,
        "--project-id": "4001",
        "--workload-id": WORKLOAD,
        "--audit-entity-type": "workload",
        "--key": str(key),
        "--output": str(output),
        **overrides,
    }
    return ["evidence", "runai", "import", *(part for item in options.items() for part in item)]


def test_cli_import_then_verify(key: Path, tmp_path: Path) -> None:
    output = tmp_path / "out" / "runai.intoto.json"
    runner = CliRunner()

    imported = runner.invoke(app, _import_args(key, output))
    assert imported.exit_code == 0, imported.output
    assert "PASS" in imported.output
    public = tmp_path / "signer.pub.pem"
    public.write_bytes(LocalSigner(key).public_pem)
    base = ["evidence", "runai", "verify", str(output), "--pubkey", str(public)]
    verified = runner.invoke(app, [*base, "--workloads", str(WORKLOADS), "--audit", str(AUDIT)])
    assert verified.exit_code == 0, verified.output
    unchecked = runner.invoke(app, base)
    assert unchecked.exit_code == 3, unchecked.output
    assert "source_not_supplied" in unchecked.output


def test_cli_exit_codes_for_failures(key: Path, tmp_path: Path) -> None:
    runner = CliRunner()
    output = tmp_path / "runai.intoto.json"
    conflicting = str(FIXTURES / "audit-conflicting.json")

    invalid = runner.invoke(app, _import_args(key, output, **{"--audit": conflicting}))
    assert invalid.exit_code == 1, invalid.output
    assert output.exists()
    output.unlink()

    refused = runner.invoke(app, _import_args(key, output, **{"--source-version": "2.19"}))
    assert refused.exit_code == 2, refused.output
    assert not output.exists()

    before = key.read_bytes()
    clobber = runner.invoke(app, _import_args(key, key))
    assert clobber.exit_code == 2, clobber.output
    assert key.read_bytes() == before

    garbage = tmp_path / "garbage.json"
    garbage.write_text("not json", encoding="utf-8")
    unreadable = runner.invoke(app, ["evidence", "runai", "verify", str(garbage)])
    assert unreadable.exit_code == 2, unreadable.output


def test_cli_refuses_to_write_into_a_sealed_capsule(key: Path, tmp_path: Path) -> None:
    capsule = tmp_path / "capsule"
    (capsule / ".seal").mkdir(parents=True)
    result = CliRunner().invoke(app, _import_args(key, capsule / "runai.intoto.json"))
    assert result.exit_code == 2, result.output
    assert not (capsule / "runai.intoto.json").exists()
