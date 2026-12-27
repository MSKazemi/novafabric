"""Tests for the generic compliance-export registry (ADR-0200 §2).

Covers:
  - GET  /api/compliance/export/kinds  — catalog completeness + field shapes
  - POST /api/compliance/export/{kind} — happy paths, auth, unknown kind,
    missing required field, builder refusal, optional run_id resolution,
    and the audit-log record every export writes.

See src/novafabric/serve/routers/compliance_exports.py.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Iterator

import pytest
import yaml

pytest.importorskip("fastapi")
pytest.importorskip("starlette")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve.app import create_app  # noqa: E402
from novafabric.serve.routers.compliance_exports import EXPORT_KINDS  # noqa: E402

VALID_TOKEN = "test-token-1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321"}
AUTH_HEADERS = {**HEADERS, "Authorization": f"Bearer {VALID_TOKEN}"}
RUN_ID = "01EXPREGTEST00000000000001"

WAVE_A_KINDS = {
    "foia",
    "whistleblower",
    "election-disclosure",
    "transparency-register",
    "accessibility-claim",
    "citizen-explanation",
    "public-incident",
    "public-annex-viii",
    "public-disclosure",
    "control-attestation",
    "rai-scorecard",
    "part11",
    "model-risk",
}


@pytest.fixture
def audit_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "dashboard-audit.jsonl"
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(path))
    return path


@pytest.fixture
def capsule_dir(tmp_path: Path) -> Path:
    base = tmp_path / "runs"
    base.mkdir()
    cdir = base / RUN_ID
    cdir.mkdir()
    manifest = {
        "schema_version": "0.1.0",
        "novafabric_version": "0.63.0",
        "run_id": RUN_ID,
        "created_at": "2026-07-24T00:00:00+00:00",
        "finished_at": "2026-07-24T00:00:01+00:00",
        "duration_ms": 1000,
        "command": ["python", "-c", "print(1)"],
        "exit_code": 0,
        "status": "success",
        "capture_mode": "cli-wrapper",
        "model_call_count": 0,
        "tool_call_count": 0,
        "mutating_tool_count": 0,
    }
    (cdir / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    (cdir / "trace.jsonl").write_text("")
    return base


@pytest.fixture
def client(capsule_dir: Path, tmp_path: Path, audit_file: Path) -> Iterator[TestClient]:
    app = create_app(
        token=VALID_TOKEN,
        capsule_dir=capsule_dir,
        db_path=tmp_path / "registry.db",
        static_dir=None,
    )
    with TestClient(app) as c:
        yield c


def _audit_entries(audit_file: Path) -> list[dict]:
    if not audit_file.exists():
        return []
    return [json.loads(line) for line in audit_file.read_text().splitlines() if line.strip()]


# ---------- GET /api/compliance/export/kinds ----------


class TestKindsCatalog:
    def test_requires_token(self, client: TestClient) -> None:
        res = client.get("/api/compliance/export/kinds", headers=HEADERS)
        assert res.status_code == 401

    def test_all_wave_a_kinds_present(self, client: TestClient) -> None:
        res = client.get("/api/compliance/export/kinds", headers=AUTH_HEADERS)
        assert res.status_code == 200
        body = res.json()
        kinds = {k["kind"] for k in body["kinds"]}
        assert kinds == WAVE_A_KINDS
        assert body["count"] == len(WAVE_A_KINDS)

    def test_registry_matches_catalog(self) -> None:
        assert set(EXPORT_KINDS) == WAVE_A_KINDS

    def test_fields_are_well_formed(self, client: TestClient) -> None:
        res = client.get("/api/compliance/export/kinds", headers=AUTH_HEADERS)
        for entry in res.json()["kinds"]:
            assert entry["label"].strip()
            assert entry["cli_equivalent"].startswith("nova export-")
            assert entry["output"] == "document"  # no Wave-A kind emits a zip
            assert entry["note"].strip()
            assert isinstance(entry["fields"], list) and entry["fields"]
            for f in entry["fields"]:
                assert set(f) == {"key", "label", "type", "required"}
                assert f["type"] in {"string", "boolean", "json"}
                assert isinstance(f["required"], bool)


# ---------- POST /api/compliance/export/{kind} ----------


class TestRunExport:
    def test_requires_token(self, client: TestClient) -> None:
        res = client.post(
            "/api/compliance/export/foia",
            json={"decision_ref": "dec-1"},
            headers=HEADERS,
        )
        assert res.status_code == 401

    def test_unknown_kind_404(self, client: TestClient) -> None:
        res = client.post(
            "/api/compliance/export/not-a-kind", json={}, headers=AUTH_HEADERS
        )
        assert res.status_code == 404
        assert "unknown export kind" in res.json()["detail"]

    def test_missing_required_field_422(self, client: TestClient) -> None:
        res = client.post(
            "/api/compliance/export/foia", json={}, headers=AUTH_HEADERS
        )
        assert res.status_code == 422
        assert "decision_ref" in res.json()["detail"]

    def test_foia_happy_path(self, client: TestClient, audit_file: Path) -> None:
        res = client.post(
            "/api/compliance/export/foia",
            json={
                "decision_ref": "dec-2026-001",
                "record_index": ["sha256:aa", "sha256:bb"],
                "redactions": [{"digest": "sha256:cc", "exemption_ref": "5 USC 552(b)(6)"}],
            },
            headers=AUTH_HEADERS,
        )
        assert res.status_code == 200
        body = res.json()
        assert body["ok"] is True
        assert body["kind"] == "foia"
        assert body["run_id"] is None
        doc = body["document"]
        assert doc["decision_ref"] == "dec-2026-001"
        assert doc["record_index"] == ["sha256:aa", "sha256:bb"]
        assert len(doc["redactions"]) == 1
        assert doc["custody_digest"]
        assert body["cli_equivalent"].startswith("nova export-foia")
        # audit-logged with cli_equivalent
        entries = [e for e in _audit_entries(audit_file) if e["action"] == "export_foia"]
        assert len(entries) == 1
        entry = entries[0]
        assert entry["result"] == "ok"
        assert entry["cli_equivalent"].startswith("nova export-foia")
        assert entry["args"]["kind"] == "foia"
        # payload values never enter the audit log — field keys only
        assert "dec-2026-001" not in json.dumps(entry["args"])

    def test_model_risk_happy_path(self, client: TestClient) -> None:
        res = client.post(
            "/api/compliance/export/model-risk",
            json={
                "model_id": "credit-scorer-v3",
                "development": ["cap:sha256:dd"],
                "independent_validation": [],
                "ongoing_monitoring": ["cap:sha256:ee"],
                "partial": ["ongoing_monitoring"],
            },
            headers=AUTH_HEADERS,
        )
        assert res.status_code == 200
        doc = res.json()["document"]
        assert doc["model_id"] == "credit-scorer-v3"
        statuses = {p["pillar"]: p["status"] for p in doc["pillars"]}
        assert statuses["development"] == "complete"
        assert statuses["independent_validation"] == "missing"
        assert statuses["ongoing_monitoring"] == "partial"

    def test_part11_happy_path(self, client: TestClient) -> None:
        res = client.post(
            "/api/compliance/export/part11",
            json={
                "capsule_root": "sha256:" + "a" * 64,
                "elements": {"record_integrity": "seal:sha256:ff"},
            },
            headers=AUTH_HEADERS,
        )
        assert res.status_code == 200
        doc = res.json()["document"]
        assert doc["capsule_root"].startswith("sha256:")
        assert doc["banner"]  # the binding medical-honesty banner (ADR-0160)
        statuses = {f["element"]: f["status"] for f in doc["fields"]}
        assert statuses["record_integrity"] == "complete"

    def test_transparency_register_happy_path(self, client: TestClient) -> None:
        res = client.post(
            "/api/compliance/export/transparency-register",
            json={
                "capsule_root": "sha256:" + "b" * 64,
                "standard": "atrs",
                "operator_declared": {"name": "Benefit triage assistant"},
            },
            headers=AUTH_HEADERS,
        )
        assert res.status_code == 200
        doc = res.json()["document"]
        assert doc["standard"] == "atrs"
        assert doc["status"] == "DRAFT"

    def test_builder_refusal_maps_to_400(
        self, client: TestClient, audit_file: Path
    ) -> None:
        # Whistleblower source protection (I-5): a source-identifying field
        # is refused by the builder, surfaced as 400, and audit-logged.
        res = client.post(
            "/api/compliance/export/whistleblower",
            json={
                "content_digest": "sha256:" + "c" * 64,
                "authenticity_attestation": "bundle:sig:1",
                "submitter_email": "leak@example.com",
            },
            headers=AUTH_HEADERS,
        )
        assert res.status_code == 400
        assert "source-identifying" in res.json()["detail"]
        entries = [
            e for e in _audit_entries(audit_file) if e["action"] == "export_whistleblower"
        ]
        assert entries and entries[-1]["result"] == "error"

    def test_whistleblower_document_says_it_is_operator_asserted(
        self, client: TestClient
    ) -> None:
        # Parity with `nova export-whistleblower --json`: the digest and signature
        # reference are copied as given, never verified (ADR-0197).
        res = client.post(
            "/api/compliance/export/whistleblower",
            json={"content_digest": "sha256:" + "c" * 64, "authenticity_attestation": "s:1"},
            headers=AUTH_HEADERS,
        )
        assert res.status_code == 200, res.text
        assert res.json()["document"]["evidence_basis"] == "operator_asserted"

    def test_invalid_enum_maps_to_400(self, client: TestClient) -> None:
        res = client.post(
            "/api/compliance/export/election-disclosure",
            json={
                "content_ref": "cid:1",
                "provenance_receipt_ref": "c2pa:sha256:11",
                "disclosure_label": "totally-real",
            },
            headers=AUTH_HEADERS,
        )
        assert res.status_code == 400
        assert "disclosure_label" in res.json()["detail"]

    @pytest.mark.parametrize(
        ("value", "status", "said"),
        [
            (["capsule://r/run1#d1"], 200, ""),
            ([], 200, ""),
            ('["capsule://r/run1#d1"]', 200, ""),  # JSON text of a list
            ({"run1": "d1"}, 400, "capsule_refs must be a list of strings, got dict"),
            (["c1", 2], 400, "capsule_refs must contain only non-empty strings"),
            ("sha256:abc", 422, "not valid JSON"),
            ('"sha256:abc"', 422, "must be a JSON array or object"),
            (7, 422, "must be a JSON array or object"),
        ],
    )
    def test_public_disclosure_takes_only_a_list_of_capsule_refs(
        self, client: TestClient, value: object, status: int, said: str
    ) -> None:
        res = client.post(
            "/api/compliance/export/public-disclosure",
            json={"capsule_refs": value},
            headers=AUTH_HEADERS,
        )
        assert res.status_code == status, res.text
        if status != 200:
            assert said in res.json()["detail"]
            assert "document" not in res.json()

    @pytest.mark.parametrize(
        ("kind", "key", "body"),
        [
            (
                "election-disclosure",
                "capsule_refs",
                {
                    "content_ref": "c",
                    "provenance_receipt_ref": "p",
                    "disclosure_label": "ai_generated",
                },
            ),
            ("foia", "record_index", {"decision_ref": "d"}),
            (
                "citizen-explanation",
                "factors",
                {"decision_ref": "d", "human_involvement": "human_reviewed"},
            ),
        ],
    )
    def test_a_list_field_takes_only_a_list_of_strings(
        self, client: TestClient, kind: str, key: str, body: dict[str, str]
    ) -> None:
        url = f"/api/compliance/export/{kind}"
        for value, said in (
            ({"a": "b"}, f"{key} must be a list of strings, got dict"),
            (["x", 2], f"{key} must contain only non-empty strings"),
        ):
            res = client.post(url, json={**body, key: value}, headers=AUTH_HEADERS)
            assert res.status_code == 400, res.text
            assert said in res.json()["detail"]
            assert "document" not in res.json()

        res = client.post(url, json={**body, key: ["first", "second"]}, headers=AUTH_HEADERS)
        assert res.status_code == 200, res.text
        assert res.json()["document"][key] == ["first", "second"]

    def test_json_field_rejects_non_json_422(self, client: TestClient) -> None:
        res = client.post(
            "/api/compliance/export/rai-scorecard",
            json={"evidence": "{not json"},
            headers=AUTH_HEADERS,
        )
        assert res.status_code == 422
        assert "evidence" in res.json()["detail"]

    def test_misspelt_key_is_refused_400_naming_it(
        self, client: TestClient, audit_file: Path
    ) -> None:
        # A dropped `partal` left ongoing_monitoring reading as complete.
        res = client.post(
            "/api/compliance/export/model-risk",
            json={
                "model_id": "credit-scorer-v3",
                "ongoing_monitoring": ["cap:sha256:ee"],
                "partal": ["ongoing_monitoring"],
            },
            headers=AUTH_HEADERS,
        )
        assert res.status_code == 400, res.text
        detail = res.json()["detail"]
        assert "'partal'" in detail
        assert "partial" in detail  # the allowed keys are listed
        records = [e for e in _audit_entries(audit_file) if e["action"] == "export_model_risk"]
        # Recorded as refused, never as an export, and without the text of the request.
        assert [(e["result"], e["error"]) for e in records] == [
            ("error", "the request was refused (HTTP 400)")
        ]

    def test_every_unknown_key_is_named(self, client: TestClient) -> None:
        res = client.post(
            "/api/compliance/export/foia",
            json={"decision_ref": "d", "redaction": [], "extra": 1},
            headers=AUTH_HEADERS,
        )
        assert res.status_code == 400, res.text
        detail = res.json()["detail"]
        assert "'extra'" in detail and "'redaction'" in detail

    def test_misspelt_required_key_is_named_not_just_missing(
        self, client: TestClient
    ) -> None:
        res = client.post(
            "/api/compliance/export/foia",
            json={"decison_ref": "d"},
            headers=AUTH_HEADERS,
        )
        assert res.status_code == 400, res.text
        assert "'decison_ref'" in res.json()["detail"]

    def test_valid_body_with_run_id_is_unchanged(self, client: TestClient) -> None:
        res = client.post(
            "/api/compliance/export/model-risk",
            json={
                "run_id": RUN_ID,
                "model_id": "m",
                "ongoing_monitoring": ["cap:sha256:ee"],
                "partial": ["ongoing_monitoring"],
            },
            headers=AUTH_HEADERS,
        )
        assert res.status_code == 200, res.text
        statuses = {p["pillar"]: p["status"] for p in res.json()["document"]["pillars"]}
        assert statuses["ongoing_monitoring"] == "partial"

    def test_whistleblower_still_forwards_extra_keys_to_its_builder(
        self, client: TestClient
    ) -> None:
        # forward_unknown: the builder, not the router, refuses a source identifier.
        res = client.post(
            "/api/compliance/export/whistleblower",
            json={
                "content_digest": "sha256:" + "c" * 64,
                "authenticity_attestation": "s:1",
                "ip_address": "10.0.0.1",
            },
            headers=AUTH_HEADERS,
        )
        assert res.status_code == 400, res.text
        assert "source-identifying" in res.json()["detail"]

    def test_optional_run_id_resolves_and_echoes(self, client: TestClient) -> None:
        res = client.post(
            "/api/compliance/export/public-incident",
            json={"run_id": RUN_ID, "incident_ref": "inc-7"},
            headers=AUTH_HEADERS,
        )
        assert res.status_code == 200
        body = res.json()
        assert body["run_id"] == RUN_ID
        assert body["document"]["draft"] is True

    def test_unknown_run_id_404(self, client: TestClient) -> None:
        res = client.post(
            "/api/compliance/export/public-incident",
            json={"run_id": "01DOESNOTEXIST000000000000", "incident_ref": "inc-7"},
            headers=AUTH_HEADERS,
        )
        assert res.status_code == 404

    def test_every_kind_minimal_happy_or_clean_error(self, client: TestClient) -> None:
        """Sweep: every registered kind answers with 200 or a clean 4xx (never 5xx)."""
        minimal: dict[str, dict] = {
            "foia": {"decision_ref": "d"},
            "whistleblower": {
                "content_digest": "sha256:" + "d" * 64,
                "authenticity_attestation": "sig:1",
            },
            "election-disclosure": {
                "content_ref": "c",
                "provenance_receipt_ref": "p",
                "disclosure_label": "ai_generated",
            },
            "transparency-register": {"capsule_root": "sha256:" + "e" * 64},
            "accessibility-claim": {"declared_standard": "wcag_2_2_aa"},
            "citizen-explanation": {
                "decision_ref": "d",
                "human_involvement": "human_reviewed",
            },
            "public-incident": {"incident_ref": "i"},
            "public-annex-viii": {"capsule_root": "sha256:" + "f" * 64},
            "public-disclosure": {},
            "control-attestation": {"capsule_root": "sha256:" + "1" * 64},
            "rai-scorecard": {},
            "part11": {"capsule_root": "sha256:" + "2" * 64},
            "model-risk": {"model_id": "m"},
        }
        assert set(minimal) == WAVE_A_KINDS
        for kind, body in minimal.items():
            res = client.post(
                f"/api/compliance/export/{kind}", json=body, headers=AUTH_HEADERS
            )
            assert res.status_code == 200, f"{kind}: {res.status_code} {res.text}"
            payload = res.json()
            assert payload["ok"] is True
            assert isinstance(payload["document"], dict)
