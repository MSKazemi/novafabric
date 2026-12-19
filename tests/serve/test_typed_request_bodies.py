"""A body field of the wrong JSON type is refused before a ``nova serve`` route acts.

Routes that take a plain JSON object read its fields by hand, so a string where a
boolean belongs was read as true (``"false"``), a string where a list belongs was
read one character at a time, and a number where text belongs was a 500.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "typed-body-token-0123456789abcdef"
HEADERS = {
    "host": "127.0.0.1:4321",
    "content-type": "application/json",
    "Authorization": f"Bearer {TOKEN}",
}

_CLASSIFY = {
    "name": "n",
    "description": "a chat helper",
    "use_case_domain": "general",
    "deployment_context": "internal",
}


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    home = tmp_path / "home" / ".novafabric"
    home.mkdir(parents=True)
    capsules = tmp_path / "capsules"
    capsules.mkdir()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(home / "audit.jsonl"))
    app = create_app(token=TOKEN, capsule_dir=capsules, db_path=None, static_dir=None)
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


WRONG = [
    ("/api/lineage/import", {"capsule_path": 5}, "capsule_path"),
    ("/api/assets/register-from-yaml", {"spec_yaml": 5}, "spec_yaml"),
    ("/api/eval/compare", {"baseline_json": 5, "candidate_json": "{}"}, "baseline_json"),
    ("/api/eval/compare", {"baseline_json": "{}", "candidate_json": ["x"]}, "candidate_json"),
    ("/api/eval/compare", {"alpha": True}, "alpha"),
    ("/api/eval/compare", {"min_samples": 5.5}, "min_samples"),
    ("/api/policy/check", {"explain": "false"}, "explain"),
    ("/api/compliance/audit/report", {"run_id": "r", "profile": {}}, "profile"),
    ("/api/compliance/examiner/pccp", {"run_id": "r", "baseline_run_id": 5}, "baseline_run_id"),
    ("/api/seal/sigstore/sign", {"capsule_id": 5}, "capsule_id"),
    ("/api/seal/sigstore/verify", {"capsule_id": 5}, "capsule_id"),
    ("/api/seal/abc/bypass", {"reason": ["x"] * 60}, "reason"),
    ("/api/seal/abc/bypass", {"key_pem": 5}, "key_pem"),
    ("/api/seal/abc/bypass", {"cert_pem": 5}, "cert_pem"),
    ("/api/seal/abc/bypass", {"target_env": 5}, "target_env"),
    ("/api/seal/abc/bypass", {"duration_hours": True}, "duration_hours"),
    ("/api/kg/ingest", {"capsule_path": 5}, "capsule_path"),
    ("/api/kg/detect", {"capsule_path": 5}, "capsule_path"),
    ("/api/kg/attack-path", {"capsule_path": "r", "from_entity": 5}, "from_entity"),
    ("/api/kg/attack-path", {"capsule_path": "r", "to_entity": 5}, "to_entity"),
    ("/api/kg/blast-radius", {"capsule_path": "r", "upstream": "false"}, "upstream"),
    ("/api/kg/blast-radius", {"capsule_path": "r", "entity": {}}, "entity"),
    ("/api/kg/aliases", {"alias": {}, "canonical": "c", "entity_type": "t"}, "alias"),
    (
        "/api/kg/aliases",
        {"alias": "a", "canonical": "c", "entity_type": "t", "confidence": None},
        "confidence",
    ),
    ("/api/kg/entity-queue/x/approve", {"canonical": 5}, "canonical"),
    ("/api/compliance/audit/bundle", {"profile": []}, "profile"),
    ("/api/compliance/euaiact/export", {"from_date": 20260101}, "from_date"),
    (
        "/api/compliance/export/c2pa",
        {"run_id": "r", "include_training_mining": "false"},
        "include_training_mining",
    ),
    ("/api/compliance/export/ropa", {"run_id": "r", "controller_name": {}}, "controller_name"),
    ("/api/compliance/pii/erase", {"subject_id": 5}, "subject_id"),
    ("/api/compliance/pii/erase", {"subject_id": "s", "capsule_ids": "abc"}, "capsule_ids"),
    ("/api/compliance/pii/erase", {"subject_id": "s", "capsule_ids": [5]}, "capsule_ids"),
    ("/api/eval/run", {"run_id": "r", "suite": 5}, "suite"),
    ("/api/eval/run", {"run_id": "r", "suite": "s", "config": "x"}, "config"),
    ("/api/policy/sign", {"db_path": 5}, "db_path"),
    ("/api/policy/sign", {"proposer_subjects": "alice"}, "proposer_subjects"),
    ("/api/policy/sign", {"approver_subjects": [None]}, "approver_subjects"),
    ("/api/governance/classify-manual", {**_CLASSIFY, "name": 5}, "name"),
    ("/api/governance/classify-manual", {**_CLASSIFY, "name": None}, "name"),
    (
        "/api/governance/classify-manual",
        {**_CLASSIFY, "uses_biometrics": "false"},
        "uses_biometrics",
    ),
    ("/api/aibom/generate", {"all": "false"}, "all"),
    ("/api/aibom/generate", {"all": True, "force": "false"}, "force"),
    ("/api/aibom/generate", {"run_id": 5}, "run_id"),
    ("/api/ingest-capsule", {"all": "false"}, "all"),
    ("/api/ingest-capsule", {"run_id": 5}, "run_id"),
    ("/api/validate-spec", {"spec_yaml": 5}, "spec_yaml"),
    ("/api/validate-spec", {"spec_yaml": None}, "spec_yaml"),
    ("/api/incidents", {"title": 5, "classification": "c"}, "title"),
    ("/api/incidents", {"title": None, "classification": "c"}, "title"),
    ("/api/incidents", {"title": "t", "classification": "c", "run_ids": "abc"}, "run_ids"),
    ("/api/evidence/r/bind", {"profile": 5}, "profile"),
    ("/api/seal/ratchet/init", {"node_id": 5}, "node_id"),
    ("/api/seal/ratchet/init", {"node_id": None}, "node_id"),
    ("/api/seal/ratchet/rotate", {"node_id": 5, "confirmed": True}, "node_id"),
    ("/api/admin/rebuild-metadata-db", {"confirmed": True, "prefix": 5}, "prefix"),
    ("/api/admin/rebuild-metadata-db", {"confirmed": True, "backend": 5}, "backend"),
    ("/api/admin/reindex-runs", {"confirmed": True, "prune": "false"}, "prune"),
    (
        "/api/compliance/export/accessibility-claim",
        {"declared_standard": "wcag_2_2_aa", "export_format_check": "false"},
        "export_format_check",
    ),
]


@pytest.mark.parametrize(
    ("path", "body", "field"), WRONG, ids=[f"{p[5:]}-{f}-{i}" for i, (p, _, f) in enumerate(WRONG)]
)
def test_a_wrong_type_is_422_and_names_the_field(
    client: TestClient, path: str, body: dict[str, Any], field: str
) -> None:
    r = client.post(path, headers=HEADERS, json=body)

    assert r.status_code == 422, r.text
    assert field in str(r.json()["detail"])


@pytest.mark.parametrize("value", ["false", "true", "no", 1, {}, None, False])
@pytest.mark.parametrize(
    ("path", "extra"),
    [
        ("/api/seal/ratchet/rotate", {"node_id": "node-a"}),
        ("/api/admin/rebuild-metadata-db", {}),
        ("/api/admin/reindex-runs", {}),
    ],
)
def test_only_the_boolean_true_confirms(
    client: TestClient, path: str, extra: dict[str, Any], value: Any
) -> None:
    r = client.post(path, headers=HEADERS, json={**extra, "confirmed": value})

    assert r.status_code == 400, r.text
    assert "confirmed=true" in r.json()["detail"]


def test_a_refused_incident_opens_nothing(client: TestClient) -> None:
    body = {"title": "t", "classification": "c", "run_ids": "abc"}
    assert client.post("/api/incidents", headers=HEADERS, json=body).status_code == 422

    listed = client.get("/api/incidents", headers=HEADERS)

    assert listed.status_code == 200, listed.text
    assert listed.json()["incidents"] == []


def test_null_optional_fields_are_still_accepted(client: TestClient) -> None:
    body = {
        "title": "t",
        "classification": "c",
        "severity": "low",
        "occurred_at": None,
        "aware_at": None,
        "run_ids": None,
    }

    r = client.post("/api/incidents", headers=HEADERS, json=body)

    assert r.status_code == 200 and r.json()["ok"] is True, r.text


def test_boolean_flags_and_extra_keys_are_still_accepted(client: TestClient) -> None:
    body = {**_CLASSIFY, "uses_biometrics": True, "is_general_purpose": None, "note": 5}

    r = client.post("/api/governance/classify-manual", headers=HEADERS, json=body)

    assert r.status_code == 200, r.text


def test_a_number_written_as_text_is_still_accepted(client: TestClient) -> None:
    body = {"baseline_json": "{}", "candidate_json": "{}", "alpha": "0.1", "min_samples": 5.0}

    r = client.post("/api/eval/compare", headers=HEADERS, json=body)

    # Past the type checks: the two results themselves are then judged invalid.
    assert r.status_code == 200 and r.json()["ok"] is False, r.text
