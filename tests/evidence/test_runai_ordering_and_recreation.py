"""Recreated resources, record order, clock skew and the fixture manifest (synthetic only)."""

from __future__ import annotations

import base64
import hashlib
import json
from itertools import permutations
from pathlib import Path
from typing import Any

import pytest

from novafabric.evidence.intoto import dsse_sign
from novafabric.evidence.runai import (
    AuditEntry,
    WorkloadRecord,
    _audit_entry,
    _workload,
    derive_runai_evidence,
    verify_runai_evidence,
)
from novafabric.evidence.signing import LocalSigner, generate_keypair

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "runai"
MANIFEST: dict[str, Any] = json.loads((FIXTURES / "MANIFEST.json").read_text(encoding="utf-8"))
OLD_ID = "a1111111-1111-4111-8111-111111111111"
NEW_ID = "a5555555-5555-4555-8555-555555555555"
SCOPE: dict[str, Any] = {
    "source_version": "3.0",
    "cluster_id": "c1111111-1111-4111-8111-111111111111",
    "project_id": "4001",
    "workload_id": OLD_ID,
    "audit_entity_type": "workload",
}


@pytest.fixture()
def signer(tmp_path: Path) -> LocalSigner:
    return LocalSigner(generate_keypair(tmp_path / "keys")[0])


def _rows(name: str, key: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = json.loads((FIXTURES / name).read_text(encoding="utf-8"))[key]
    return rows


def _workload_row(**change: Any) -> dict[str, Any]:
    return {**_rows("workloads.json", "workloads")[0], **change}


def _event(**change: Any) -> dict[str, Any]:
    return {**_rows("audit.json", "audit_logs")[0], **change}


def _save(tmp_path: Path, key: str, rows: list[dict[str, Any]]) -> Path:
    path = tmp_path / f"{key}.json"
    path.write_text(json.dumps({key: rows}), encoding="utf-8")
    return path


def _predicate(
    signer: LocalSigner,
    tmp_path: Path,
    workloads: list[dict[str, Any]],
    audit: list[dict[str, Any]],
    **scope: str,
) -> dict[str, Any]:
    envelope = derive_runai_evidence(
        _save(tmp_path, "workloads", workloads),
        _save(tmp_path, "audit_logs", audit),
        signer=signer,
        **{**SCOPE, **scope},
    )
    predicate: dict[str, Any] = json.loads(base64.b64decode(envelope["payload"]))["predicate"]
    return predicate


def _recreated() -> list[dict[str, Any]]:
    """A workload deleted and submitted again under the same name, with a new ID."""
    return [
        _workload_row(deletedAt="2026-01-10T11:30:00Z"),
        _workload_row(id=NEW_ID, createdAt="2026-01-10T12:00:00Z"),
    ]


@pytest.mark.parametrize(("chosen", "linked"), [(OLD_ID, "evt-old"), (NEW_ID, "evt-new")])
def test_recreated_workload_keeps_each_incarnation_apart(
    signer: LocalSigner, tmp_path: Path, chosen: str, linked: str
) -> None:
    audit = [_event(id="evt-old"), _event(id="evt-new", entity_id=NEW_ID)]
    predicate = _predicate(signer, tmp_path, _recreated(), audit, workload_id=chosen)

    assert predicate["workload"]["workload_id"] == chosen
    assert [r["audit_id"] for r in predicate["audit_records"]] == [linked]
    assert predicate["coverage"]["audit_other_entity"] == 1
    assert predicate["status"] == "PASS"


def test_recreated_workload_is_not_given_the_old_incarnations_records(
    signer: LocalSigner, tmp_path: Path
) -> None:
    predicate = _predicate(signer, tmp_path, _recreated(), [_event()], workload_id=NEW_ID)

    assert predicate["audit_records"] == []
    assert predicate["status"] == "UNKNOWN"


def test_an_id_reused_for_a_second_creation_is_invalid(
    signer: LocalSigner, tmp_path: Path
) -> None:
    workloads = [_workload_row(), _workload_row(createdAt="2026-01-10T12:00:00Z")]
    predicate = _predicate(signer, tmp_path, workloads, [_event()])

    assert (predicate["status"], predicate["workload"]) == ("INVALID", None)
    assert predicate["audit_records"] == []


def test_record_order_does_not_change_what_is_derived(
    signer: LocalSigner, tmp_path: Path
) -> None:
    workloads = _rows("workloads.json", "workloads")
    audit = [
        _event(id="evt-2", action="delete", timestamp="2026-01-10T12:00:00Z"),
        _event(),
        _event(),  # a retried export page
        _event(id="evt-3", entity_id=NEW_ID),
    ]
    derived = []
    for order in permutations(audit):
        predicate = _predicate(signer, tmp_path, workloads[::-1], list(order))
        for varies in ("derived_at", "audit_source", "workload_source"):
            del predicate[varies]
        derived.append(predicate)

    assert all(item == derived[0] for item in derived)
    assert [r["audit_id"] for r in derived[0]["audit_records"]] == ["evt-1", "evt-2"]
    assert derived[0]["reasons"] == ["audit_duplicate"]


def test_reordering_a_source_after_signing_fails_verification(
    signer: LocalSigner, tmp_path: Path
) -> None:
    rows = [_event(), _event(id="evt-2")]
    workloads = _save(tmp_path, "workloads", [_workload_row()])
    audit = _save(tmp_path, "audit_logs", rows)
    envelope = derive_runai_evidence(workloads, audit, signer=signer, **SCOPE)
    _save(tmp_path, "audit_logs", rows[::-1])

    result = verify_runai_evidence(
        envelope,
        trusted_public_key_pem=signer.public_pem,
        workload_export=workloads,
        audit_export=audit,
    )
    assert (result.status, result.reasons) == ("INVALID", ["source_digest_mismatch"])


@pytest.mark.parametrize(
    "timestamp",
    [
        "1999-01-01T00:00:00Z",  # long before the workload was created
        "2099-01-01T00:00:00Z",  # long after derivation
        "2026-01-10T12:00:00+02:00",
        None,
    ],
)
def test_clock_skew_neither_breaks_nor_makes_a_link(
    signer: LocalSigner, tmp_path: Path, timestamp: str | None
) -> None:
    audit = [
        _event(timestamp=timestamp),
        # Same instant as the workload's creation, another workload: time joins nothing.
        _event(id="evt-2", entity_id=NEW_ID),
    ]
    predicate = _predicate(signer, tmp_path, [_workload_row()], audit)

    assert [r["audit_id"] for r in predicate["audit_records"]] == ["evt-1"]
    assert predicate["audit_records"][0]["timestamp"] == timestamp
    assert predicate["status"] == "PASS"


def test_a_retry_that_differs_only_by_clock_is_a_conflict(
    signer: LocalSigner, tmp_path: Path
) -> None:
    audit = [_event(), _event(timestamp="2026-01-10T10:00:01Z")]
    predicate = _predicate(signer, tmp_path, [_workload_row()], audit)

    assert predicate["status"] == "INVALID"
    assert predicate["audit_records"] == []


def test_fixtures_match_their_manifest() -> None:
    present = {p.name for p in FIXTURES.glob("*.json")} - {"MANIFEST.json"}
    assert present == set(MANIFEST["sha256"])
    for name, digest in MANIFEST["sha256"].items():
        assert hashlib.sha256((FIXTURES / name).read_bytes()).hexdigest() == digest, name


def test_fixtures_and_importer_use_only_fields_of_the_pinned_schema() -> None:
    schemas = MANIFEST["upstream_schema"]["files"]
    for name in MANIFEST["sha256"]:
        for key, rows in json.loads((FIXTURES / name).read_text(encoding="utf-8")).items():
            if key != "total":
                assert {f for row in rows for f in row} <= set(schemas[key]["fields"]), name

    class Recorder(dict[str, Any]):
        read: set[str] = set()

        def get(self, key: str, default: Any = None) -> Any:
            self.read.add(key)
            return super().get(key, default)

    parsed: list[tuple[str, Any, dict[str, Any], type[WorkloadRecord] | type[AuditEntry]]] = [
        ("workloads", _workload, _workload_row(), WorkloadRecord),
        ("audit_logs", _audit_entry, _event(), AuditEntry),
    ]
    for key, parse, row, model in parsed:
        recorder = Recorder(row)
        recorder.read = set()
        assert isinstance(parse(recorder), model)
        assert recorder.read <= set(schemas[key]["fields"]), key


@pytest.mark.parametrize("case", MANIFEST["oracle"], ids=lambda case: str(case["audit"]))
def test_fixture_oracle_totals(signer: LocalSigner, case: dict[str, Any]) -> None:
    envelope = derive_runai_evidence(
        FIXTURES / case["workloads"], FIXTURES / case["audit"], signer=signer, **SCOPE
    )
    predicate = json.loads(base64.b64decode(envelope["payload"]))["predicate"]

    assert predicate["status"] == case["status"]
    assert [r["audit_id"] for r in predicate["audit_records"]] == case["audit_ids"]
    assert predicate["coverage"] == case["coverage"]


def _paged(tmp_path: Path, next_offset: int | None) -> Path:
    path = tmp_path / "page.json"
    body = {"next": next_offset, "workloads": [_workload_row()]}
    path.write_text(json.dumps(body), encoding="utf-8")
    return path


def test_a_workload_list_with_a_next_page_is_partial(
    signer: LocalSigner, tmp_path: Path
) -> None:
    workloads = _paged(tmp_path, 1)
    audit = _save(tmp_path, "audit_logs", [_event()])
    envelope = derive_runai_evidence(workloads, audit, signer=signer, **SCOPE)
    predicate = json.loads(base64.b64decode(envelope["payload"]))["predicate"]

    assert predicate["status"] == "UNKNOWN"
    assert predicate["reasons"] == ["workload_partial_export"]
    assert predicate["coverage"]["workload_partial_export"] is True
    result = verify_runai_evidence(
        envelope,
        trusted_public_key_pem=signer.public_pem,
        workload_export=workloads,
        audit_export=audit,
    )
    assert (result.status, result.reasons) == ("UNKNOWN", ["workload_partial_export"])


def test_a_statement_signed_before_page_detection_is_unknown_not_invalid(
    signer: LocalSigner, tmp_path: Path
) -> None:
    workloads = _paged(tmp_path, 1)
    audit = _save(tmp_path, "audit_logs", [_event()])
    envelope = derive_runai_evidence(workloads, audit, signer=signer, **SCOPE)
    statement = json.loads(base64.b64decode(envelope["payload"]))
    predicate = statement["predicate"]
    # What the earlier importer signed for the same files.
    predicate["coverage"].pop("workload_partial_export", None)
    predicate.update(status="PASS", reasons=[])

    result = verify_runai_evidence(
        dsse_sign(statement, signer),
        trusted_public_key_pem=signer.public_pem,
        workload_export=workloads,
        audit_export=audit,
    )
    assert (result.status, result.reasons) == ("UNKNOWN", ["workload_partial_export"])


def test_a_last_page_is_not_partial(signer: LocalSigner, tmp_path: Path) -> None:
    envelope = derive_runai_evidence(
        _paged(tmp_path, None),
        _save(tmp_path, "audit_logs", [_event()]),
        signer=signer,
        **SCOPE,
    )
    predicate = json.loads(base64.b64decode(envelope["payload"]))["predicate"]

    assert predicate["status"] == "PASS"
    # Left out when false, so an earlier verifier still accepts the statement.
    assert "workload_partial_export" not in predicate["coverage"]
