"""One made-up action through both importers: the Run:ai exports and the Kubernetes audit log.

The guide documents what each statement records and what each verifier says when the two
sources disagree. The tables there are the expected values here, so they cannot drift.
All records are synthetic; nothing here shows how Run:ai or a cluster behaves.
"""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from novafabric.evidence.k8s_audit import (
    AuditRecord,
    derive_k8s_audit_evidence,
    verify_k8s_audit_evidence,
)
from novafabric.evidence.runai import (
    AuditEntry,
    WorkloadRecord,
    derive_runai_evidence,
    verify_runai_evidence,
)
from novafabric.evidence.signing import LocalSigner, generate_keypair

ROOT = Path(__file__).resolve().parents[2]
GUIDE = ROOT / "docs" / "integrations" / "runai.md"
RUNAI = ROOT / "tests" / "fixtures" / "runai"
FIELDS = "What each statement records"
OUTCOMES = "Where they can disagree, and what the verifiers say"
SCOPE: dict[str, Any] = {
    "source_version": "3.0",
    "cluster_id": "c1111111-1111-4111-8111-111111111111",
    "project_id": "4001",
    "workload_id": "a1111111-1111-4111-8111-111111111111",
    "audit_entity_type": "workload",
}
#: The Kubernetes side of the action in the Run:ai fixture. The object kind and the
#: account are invented: the public Run:ai pages we read do not name the account.
K8S_EVENT: dict[str, Any] = {
    "apiVersion": "audit.k8s.io/v1",
    "kind": "Event",
    "level": "Metadata",
    "auditID": "33333333-3333-4333-8333-333333333333",
    "stage": "ResponseComplete",
    "verb": "create",
    "user": {"username": "system:serviceaccount:example:made-up-component"},
    "objectRef": {"resource": "jobs", "namespace": "runai-demo", "name": "train-demo"},
    "responseStatus": {"code": 201},
    "annotations": {"authorization.k8s.io/decision": "allow"},
    "requestReceivedTimestamp": "2026-01-10T10:00:01.000000Z",
    "stageTimestamp": "2026-01-10T10:00:01.100000Z",
}


def _runai_rows() -> list[dict[str, Any]]:
    text = (RUNAI / "audit.json").read_text(encoding="utf-8")
    rows: list[dict[str, Any]] = json.loads(text)["audit_logs"]
    return rows


@dataclass
class Sources:
    """What each side says, and which file is changed after both statements are signed."""

    runai: list[dict[str, Any]] = field(default_factory=_runai_rows)
    k8s: list[dict[str, Any]] = field(default_factory=lambda: [copy.deepcopy(K8S_EVENT)])
    edited: str | None = None


def _agree(s: Sources) -> None:
    # Same actor on both sides, so that this really is the agreeing control.
    s.k8s[0]["user"]["username"] = s.runai[0]["subject"]


def _different_actors(s: Sources) -> None:
    assert s.k8s[0]["user"]["username"] != s.runai[0]["subject"]


def _different_actions(s: Sources) -> None:
    s.k8s[0]["verb"] = "delete"


def _refused(s: Sources) -> None:
    s.k8s[0]["responseStatus"]["code"] = 403
    s.k8s[0]["annotations"]["authorization.k8s.io/decision"] = "forbid"


def _a_day_apart(s: Sources) -> None:
    s.k8s[0]["requestReceivedTimestamp"] = "2026-01-11T10:00:01.000000Z"
    s.k8s[0]["stageTimestamp"] = "2026-01-11T10:00:01.100000Z"


def _another_event_only(s: Sources) -> None:
    s.k8s[0]["objectRef"] = {"resource": "configmaps", "namespace": "runai-demo", "name": "x"}


def _another_namespace_only(s: Sources) -> None:
    s.k8s[0]["objectRef"]["namespace"] = "other"


def _no_runai_record(s: Sources) -> None:
    s.runai = [row for row in s.runai if row["entity_id"] != SCOPE["workload_id"]]
    assert s.runai


def _runai_edited(s: Sources) -> None:
    s.edited = "runai"


def _k8s_edited(s: Sources) -> None:
    s.edited = "k8s"


def _runai_contradicts(s: Sources) -> None:
    s.runai.append({**s.runai[0], "subject": "someone-else@example.com"})


def _k8s_contradicts(s: Sources) -> None:
    s.k8s.append({**s.k8s[0], "verb": "delete"})


CASES: dict[str, Callable[[Sources], None]] = {
    "Both record the action": _agree,
    "They name different actors": _different_actors,
    "They name different actions": _different_actions,
    "One says it succeeded, the other that it was refused": _refused,
    "Their times are a day apart": _a_day_apart,
    "The Kubernetes log has other events of the namespace, not this one": _another_event_only,
    "The Kubernetes log has nothing for the namespace": _another_namespace_only,
    "The Run:ai audit log has no record of the workload": _no_runai_record,
    "The Run:ai audit log was edited after signing": _runai_edited,
    "The Kubernetes log was edited after signing": _k8s_edited,
    "The Run:ai audit log contradicts itself": _runai_contradicts,
    "The Kubernetes log contradicts itself": _k8s_contradicts,
}


def _table(heading: str) -> dict[str, tuple[list[str], list[str]]]:
    """The table under ``heading``: first cell -> the code spans of the other two cells."""
    _, found, rest = GUIDE.read_text(encoding="utf-8").partition(f"### {heading}\n")
    assert found, f"no section {heading!r} in {GUIDE.name}"
    lines = [line for line in rest.split("\n#")[0].splitlines() if line.startswith("|")]
    table: dict[str, tuple[list[str], list[str]]] = {}
    for line in lines[2:]:
        first, runai, k8s = (cell.strip() for cell in line.strip("|").split("|"))
        assert first not in table, f"{first!r} is listed twice"
        table[first] = (re.findall(r"`([^`]+)`", runai), re.findall(r"`([^`]+)`", k8s))
    return table


@pytest.fixture()
def signer(tmp_path: Path) -> LocalSigner:
    return LocalSigner(generate_keypair(tmp_path / "keys")[0])


def _run(tmp_path: Path, signer: LocalSigner, sources: Sources) -> tuple[list[str], list[str]]:
    """Derive and verify both statements; return ``[status, *reasons]`` for each."""
    workloads = RUNAI / "workloads.json"
    runai, k8s = tmp_path / "audit.json", tmp_path / "audit.jsonl"
    runai.write_text(json.dumps({"audit_logs": sources.runai}), encoding="utf-8")
    k8s.write_text("".join(json.dumps(e) + "\n" for e in sources.k8s), encoding="utf-8")

    runai_statement = derive_runai_evidence(workloads, runai, signer=signer, **SCOPE)
    k8s_statement = derive_k8s_audit_evidence(k8s, namespaces=["runai-demo"], signer=signer)

    if sources.edited is not None:
        path = {"runai": runai, "k8s": k8s}[sources.edited]
        text = path.read_text(encoding="utf-8")
        assert "train-demo" in text
        path.write_text(text.replace("train-demo", "other-demo"), encoding="utf-8")

    pem = signer.public_pem
    left = verify_runai_evidence(
        runai_statement, trusted_public_key_pem=pem, workload_export=workloads, audit_export=runai
    )
    right = verify_k8s_audit_evidence(k8s_statement, trusted_public_key_pem=pem, audit_log=k8s)
    return [left.status, *left.reasons], [right.status, *right.reasons]


def test_the_guide_lists_every_field_each_statement_records() -> None:
    rows = _table(FIELDS).values()
    # `cluster_id` and `tenant_id` are in both Run:ai record types; the guide names each once.
    runai = sorted(name for left, _ in rows for name in left)
    k8s = sorted(name for _, right in rows for name in right)

    assert runai == sorted({*WorkloadRecord.model_fields, *AuditEntry.model_fields})
    assert k8s == sorted(AuditRecord.model_fields)


def test_the_guide_and_the_cases_cover_each_other() -> None:
    assert list(_table(OUTCOMES)) == list(CASES)


@pytest.mark.parametrize("case", list(CASES))
def test_each_verifier_says_what_the_guide_documents(
    tmp_path: Path, signer: LocalSigner, case: str
) -> None:
    sources = Sources()
    CASES[case](sources)
    assert _run(tmp_path, signer, sources) == _table(OUTCOMES)[case]
