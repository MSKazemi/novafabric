"""Tests for compliance API endpoints added in BQ-005 dashboard integration."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

fastapi_installed = pytest.importorskip("fastapi")
pytest.importorskip("starlette")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve.app import create_app  # noqa: E402

VALID_TOKEN = "test-compliance-token-1234"
LOCALHOST_HEADERS = {"host": "127.0.0.1:4321"}
AUTH_HEADERS = {**LOCALHOST_HEADERS, "Authorization": f"Bearer {VALID_TOKEN}"}


@pytest.fixture
def capsule_dir(tmp_path: Path) -> Path:
    base = tmp_path / "runs"
    base.mkdir()
    run_id = "01COMPLIANCE000000000001"
    cdir = base / run_id
    cdir.mkdir()
    manifest = {
        "schema_version": "0.1.0",
        "novafabric_version": "0.15.0",
        "run_id": run_id,
        "created_at": "2026-05-17T10:00:00+00:00",
        "finished_at": "2026-05-17T10:00:01+00:00",
        "duration_ms": 1000,
        "command": ["python", "-c", "print('hi')"],
        "exit_code": 0,
        "status": "success",
        "capture_mode": "cli-wrapper",
        "model_call_count": 1,
        "tool_call_count": 0,
        "mutating_tool_count": 0,
    }
    (cdir / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    (cdir / "trace.jsonl").write_text(
        json.dumps({"span_id": "root", "name": "test", "kind": "internal"}) + "\n"
    )
    (cdir / "model-calls.jsonl").write_text("")
    (cdir / "tool-calls.jsonl").write_text("")
    return base


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "registry.db"


@pytest.fixture
def client(capsule_dir: Path, db_path: Path) -> TestClient:
    app = create_app(
        token=VALID_TOKEN,
        capsule_dir=capsule_dir,
        db_path=db_path,
        static_dir=None,
    )
    return TestClient(app, raise_server_exceptions=False)


# ---------- Tool permission events ----------

def test_tool_permission_events_no_db_returns_empty(client: TestClient, tmp_path: Path) -> None:
    run_id = "01COMPLIANCE000000000001"
    r = client.get(
        f"/api/runs/{run_id}/tool-permission-events",
        headers=AUTH_HEADERS,
    )
    assert r.status_code == 200
    body = r.json()
    assert body["run_id"] == run_id
    assert body["events"] == []


def test_tool_permission_events_with_index(client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from novafabric.compliance.tool_permission.index import PermissionEventIndex
    from novafabric.compliance.tool_permission.models import ToolPermissionEvent

    db_path = tmp_path / "compliance" / "tool_permission_idx.db"
    db_path.parent.mkdir(parents=True)
    idx = PermissionEventIndex(db_path)
    with idx:
        event = ToolPermissionEvent(
            capsule_id="01COMPLIANCE000000000001",
            event_id="evt-001",
            tool_name="write_file",
            tool_id="tool-001",
            policy_id="policy-001",
            permission_level="filesystem",
            decision="allowed",
            authorising_identity="system",
            human_approval_required=False,
            human_approval_obtained=None,
            approval_principal=None,
            decision_latency_ms=3,
            capsule_timestamp_utc="2026-05-17T10:00:00Z",
        )
        idx.record(event)

    monkeypatch.setenv("NOVAFABRIC_TOOL_PERMISSION_DB_PATH", str(db_path))

    run_id = "01COMPLIANCE000000000001"
    r = client.get(
        f"/api/runs/{run_id}/tool-permission-events",
        headers=AUTH_HEADERS,
    )
    assert r.status_code == 200
    body = r.json()
    assert len(body["events"]) == 1
    ev = body["events"][0]
    assert ev["tool_name"] == "write_file"
    assert ev["decision"] == "allowed"
    assert ev["permission_level"] == "filesystem"


def test_tool_permission_events_requires_auth(client: TestClient) -> None:
    r = client.get(
        "/api/runs/01COMPLIANCE000000000001/tool-permission-events",
        headers=LOCALHOST_HEADERS,
    )
    assert r.status_code == 401


# ---------- Compliance exports ----------

def test_annex_iv_404_on_unknown_run(client: TestClient) -> None:
    r = client.get(
        "/api/compliance/annex-iv",
        params={"run_id": "UNKNOWN", "deployment_id": "dep-001"},
        headers=AUTH_HEADERS,
    )
    assert r.status_code == 404


def test_annex_iv_requires_auth(client: TestClient) -> None:
    r = client.get(
        "/api/compliance/annex-iv",
        params={"run_id": "01COMPLIANCE000000000001", "deployment_id": "dep-001"},
        headers=LOCALHOST_HEADERS,
    )
    assert r.status_code == 401


def test_annex_iv_returns_document(client: TestClient) -> None:
    pytest.importorskip("novafabric.compliance.export.annex_iv")
    run_id = "01COMPLIANCE000000000001"
    r = client.get(
        "/api/compliance/annex-iv",
        params={"run_id": run_id, "deployment_id": "dep-001"},
        headers=AUTH_HEADERS,
    )
    assert r.status_code == 200
    body = r.json()
    assert body["run_id"] == run_id
    assert body["deployment_id"] == "dep-001"
    assert "document" in body
    assert "complete_elements" in body
    assert "total_elements" in body


def test_nis2_404_on_unknown_run(client: TestClient) -> None:
    r = client.get(
        "/api/compliance/nis2",
        params={"run_id": "UNKNOWN", "incident_id": "INC-001"},
        headers=AUTH_HEADERS,
    )
    assert r.status_code == 404


def test_nis2_rejects_invalid_phase(client: TestClient) -> None:
    run_id = "01COMPLIANCE000000000001"
    r = client.get(
        "/api/compliance/nis2",
        params={"run_id": run_id, "incident_id": "INC-001", "phase": 9},
        headers=AUTH_HEADERS,
    )
    assert r.status_code == 422


def test_nis2_returns_report(client: TestClient) -> None:
    pytest.importorskip("novafabric.compliance.export.nis2")
    run_id = "01COMPLIANCE000000000001"
    r = client.get(
        "/api/compliance/nis2",
        params={"run_id": run_id, "incident_id": "INC-001", "phase": 1},
        headers=AUTH_HEADERS,
    )
    assert r.status_code == 200
    body = r.json()
    assert body["run_id"] == run_id
    assert body["incident_id"] == "INC-001"
    assert body["phase"] == 1
    assert "report" in body


def test_subject_proof_requires_auth(client: TestClient) -> None:
    r = client.get(
        "/api/compliance/subject-proof",
        params={"subject_id": "user@example.com"},
        headers=LOCALHOST_HEADERS,
    )
    assert r.status_code == 401


def test_subject_proof_503_without_pepper(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NOVA_PII_PEPPER", raising=False)
    r = client.get(
        "/api/compliance/subject-proof",
        params={"subject_id": "user@example.com"},
        headers=AUTH_HEADERS,
    )
    assert r.status_code == 503


def test_subject_proof_empty_when_no_index(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVA_PII_PEPPER", "test-pepper-value")
    r = client.get(
        "/api/compliance/subject-proof",
        params={"subject_id": "user@example.com"},
        headers=AUTH_HEADERS,
    )
    assert r.status_code == 200
    body = r.json()
    assert "subject_id_hmac" in body
    assert body["subject_id_hmac"].startswith("sha256:")
    assert body["records"] == []


def test_subject_proof_with_records(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers the lookup_subject path when the redaction index exists with records."""
    import hashlib
    import hmac as _hmac

    from novafabric.compliance.pii.index import RedactionSubjectIndex

    pepper = b"test-pepper-value"
    subject_id = "user@example.com"
    mac = _hmac.new(pepper, subject_id.encode("utf-8"), hashlib.sha256)
    subject_hmac = "sha256:" + mac.hexdigest()

    nova_home = tmp_path / "nova"
    db_dir = nova_home / "compliance"
    db_dir.mkdir(parents=True)
    db_path = db_dir / "redaction_subject_idx.db"
    with RedactionSubjectIndex(db_path) as idx:
        idx.record(
            subject_id_hmac=subject_hmac,
            capsule_id="CAP-001",
            field_path="payload.user_email",
            legal_basis="GDPR Art.17",
            redacted_at_utc="2026-05-17T10:00:00Z",
        )

    monkeypatch.setenv("NOVA_PII_PEPPER", "test-pepper-value")
    monkeypatch.setenv("NOVAFABRIC_HOME", str(nova_home))

    r = client.get(
        "/api/compliance/subject-proof",
        params={"subject_id": subject_id},
        headers=AUTH_HEADERS,
    )
    assert r.status_code == 200
    body = r.json()
    assert body["subject_id_hmac"] == subject_hmac
    assert len(body["records"]) == 1
    rec = body["records"][0]
    assert rec["capsule_id"] == "CAP-001"
    assert rec["field_path"] == "payload.user_email"
    assert "generated_at" in body


def test_annex_iv_raises_422_on_export_failure(
    client: TestClient, capsule_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers the generic exception branch in annex-iv export."""
    from unittest.mock import MagicMock, patch

    run_id = "01COMPLIANCE000000000001"
    mock_exporter = MagicMock()
    mock_exporter.build_annex_iv_document.side_effect = ValueError("export boom")

    with patch("novafabric.compliance.export.annex_iv.AnnexIVExporter", return_value=mock_exporter):
        r = client.get(
            "/api/compliance/annex-iv",
            params={"run_id": run_id, "deployment_id": "dep-001"},
            headers=AUTH_HEADERS,
        )
    assert r.status_code == 422
    detail = r.json().get("detail", "")
    # The library's text stays in the server log; the caller gets a reference.
    assert "export boom" not in detail
    assert detail.startswith("Annex IV export failed") and "error ref" in detail


def test_nis2_raises_422_on_export_failure(
    client: TestClient, capsule_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers the generic exception branch in nis2 export."""
    from unittest.mock import MagicMock, patch

    run_id = "01COMPLIANCE000000000001"
    mock_exporter = MagicMock()
    mock_exporter.build_nis2_report.side_effect = RuntimeError("nis2 boom")

    with patch("novafabric.compliance.export.nis2.NIS2Exporter", return_value=mock_exporter):
        r = client.get(
            "/api/compliance/nis2",
            params={"run_id": run_id, "incident_id": "INC-001", "phase": 2},
            headers=AUTH_HEADERS,
        )
    assert r.status_code == 422
    detail = r.json().get("detail", "")
    assert "nis2 boom" not in detail
    assert detail.startswith("NIS2 export failed") and "error ref" in detail


# ---------- GDPR RoPA export (nova export-ropa) ----------

def test_export_ropa_returns_document(client: TestClient, capsule_dir: Path) -> None:
    run_id = "01COMPLIANCE000000000001"
    r = client.post(
        "/api/compliance/export/ropa",
        json={"run_id": run_id, "controller_name": "ACME Corp", "controller_contact": "dpo@acme.example"},
        headers=AUTH_HEADERS,
    )
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["run_id"] == run_id
    assert "completeness" in body
    assert "document" in body
    assert isinstance(body["missing_fields"], list)


def test_export_ropa_missing_run_id(client: TestClient) -> None:
    r = client.post(
        "/api/compliance/export/ropa",
        json={},
        headers=AUTH_HEADERS,
    )
    assert r.status_code == 422


# ---------- AI-SBOM export (nova export-aibom) ----------

def test_export_aibom_returns_bom(client: TestClient, capsule_dir: Path) -> None:
    run_id = "01COMPLIANCE000000000001"
    r = client.post(
        "/api/compliance/export/aibom",
        json={"run_id": run_id},
        headers=AUTH_HEADERS,
    )
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["run_id"] == run_id
    assert body["bom_format"] == "CycloneDX"
    assert isinstance(body["components"], list)
    assert isinstance(body["component_count"], int)


def test_export_aibom_missing_run_id(client: TestClient) -> None:
    r = client.post(
        "/api/compliance/export/aibom",
        json={},
        headers=AUTH_HEADERS,
    )
    assert r.status_code == 422


# ---------- NIST AI RMF export (nova export-nist-rmf) ----------

def test_export_nist_rmf_returns_report(client: TestClient, capsule_dir: Path) -> None:
    run_id = "01COMPLIANCE000000000001"
    r = client.post(
        "/api/compliance/export/nist-rmf",
        json={"run_id": run_id},
        headers=AUTH_HEADERS,
    )
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["run_id"] == run_id
    assert "risk_level" in body
    assert isinstance(body["metrics"], list)
    assert isinstance(body["missing_evidence"], list)
    # The console draws these; it must not average the metrics itself.
    for function in ("govern", "map", "measure", "manage"):
        score = body[f"{function}_score"]
        assert score is None or 0.0 <= score <= 1.0
    # The capsule records a successful run and no deployment environment.
    assert body["manage_score"] is None
    mg41 = next(m for m in body["metrics"] if m["metric_id"] == "MG-4.1")
    assert mg41["value"] is None


def test_export_nist_rmf_missing_run_id(client: TestClient) -> None:
    r = client.post(
        "/api/compliance/export/nist-rmf",
        json={},
        headers=AUTH_HEADERS,
    )
    assert r.status_code == 422


# ---------- AIBOM status (nova aibom status) ----------

def test_aibom_status_no_capsules(client: TestClient) -> None:
    r = client.get(
        "/api/aibom/status",
        headers=AUTH_HEADERS,
    )
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert "coverage_status" in body
    assert "cra_deadline" in body
    assert "total_capsules" in body


def test_aibom_status_counts_aibom_files(
    client: TestClient, capsule_dir: Path
) -> None:
    run_id = "01COMPLIANCE000000000001"
    aibom_file = capsule_dir / run_id / "aibom.json"
    aibom_file.write_text(_VALID_BOM)
    r = client.get(
        "/api/aibom/status",
        headers=AUTH_HEADERS,
    )
    assert r.status_code == 200
    body = r.json()
    assert body["capsules_with_aibom"] >= 1
    assert body["coverage_status"] in {"partial", "complete"}


def test_aibom_status_is_not_complete_while_a_capsule_lacks_its_manifest(
    client: TestClient, capsule_dir: Path
) -> None:
    (capsule_dir / "01COMPLIANCE000000000001" / "aibom.json").write_text(_VALID_BOM)
    (capsule_dir / "lost").mkdir()
    (capsule_dir / "lost" / "trace.jsonl").write_text("{}\n")

    body = client.get("/api/aibom/status", headers=AUTH_HEADERS).json()

    assert (body["total_capsules"], body["capsules_left_out"]) == (2, 1)
    assert body["capsules_missing_aibom"] == 0
    assert body["coverage_status"] == "partial"


_VALID_BOM = (
    '{"bomFormat": "CycloneDX", "specVersion": "1.7",'
    ' "serialNumber": "urn:uuid:00000000-0000-0000-0000-000000000000",'
    ' "components": [{"bom-ref": "m1", "type": "machine-learning-model", "name": "m"}]}'
)


@pytest.mark.parametrize(
    "content",
    [
        "",
        "{not json",
        "[]",
        '{"bomFormat": "CycloneDX"}',
        '{"metadata": []}',
        _VALID_BOM[:-1] + ', "metadata": "x"}',
    ],
    ids=["empty", "corrupt", "not-an-object", "header-only", "bad-metadata", "bad-shape"],
)
def test_aibom_status_does_not_cover_an_invalid_bom(
    client: TestClient, capsule_dir: Path, content: str
) -> None:
    (capsule_dir / "01COMPLIANCE000000000001" / "aibom.json").write_text(content)
    body = client.get("/api/aibom/status", headers=AUTH_HEADERS).json()
    assert body["capsules_with_aibom"] == 0
    assert body["capsules_invalid_aibom"] == 1
    assert body["capsules_missing_aibom"] == body["total_capsules"] - 1
    assert body["coverage_status"] != "complete"


def test_aibom_status_does_not_follow_a_linked_bom(
    client: TestClient, capsule_dir: Path, tmp_path: Path
) -> None:
    target = tmp_path / "elsewhere.json"
    target.write_text(_VALID_BOM)
    (capsule_dir / "01COMPLIANCE000000000001" / "aibom.json").symlink_to(target)
    body = client.get("/api/aibom/status", headers=AUTH_HEADERS).json()
    assert body["capsules_with_aibom"] == 0
    assert body["capsules_invalid_aibom"] == 1


def test_aibom_status_covers_a_generated_bom(client: TestClient) -> None:
    r = client.post("/api/aibom/generate", json={"all": True}, headers=AUTH_HEADERS)
    assert r.status_code == 200, r.text
    body = client.get("/api/aibom/status", headers=AUTH_HEADERS).json()
    assert body["capsules_with_aibom"] == body["total_capsules"] > 0
    assert body["capsules_invalid_aibom"] == 0
    assert body["coverage_status"] == "complete"


def test_aibom_status_counts_a_sealed_capsule_as_the_cli_does(
    client: TestClient, capsule_dir: Path
) -> None:
    from novafabric.cli.aibom import _count_capsule_coverage

    manifest = (capsule_dir / "01COMPLIANCE000000000001" / "capsule.yaml").read_text()
    for name in ("covered", "invalid", "sealed", "sealed-covered", "sealed-invalid"):
        (capsule_dir / name).mkdir()
        (capsule_dir / name / "capsule.yaml").write_text(manifest)
        if name.startswith("sealed"):
            (capsule_dir / name / ".seal").mkdir()
    for name in ("covered", "sealed-covered"):
        (capsule_dir / name / "aibom.json").write_text(_VALID_BOM)
    for name in ("invalid", "sealed-invalid"):
        (capsule_dir / name / "aibom.json").write_text("")

    body = client.get("/api/aibom/status", headers=AUTH_HEADERS).json()

    total, covered, invalid, sealed = _count_capsule_coverage(capsule_dir)
    assert (total, covered, invalid, sealed) == (6, 2, 2, 1)
    assert body["total_capsules"] == total
    assert body["capsules_with_aibom"] == covered
    assert body["capsules_invalid_aibom"] == invalid
    assert body["capsules_sealed_without_aibom"] == sealed
    assert body["capsules_missing_aibom"] == total - covered - invalid - sealed


def test_aibom_status_over_its_time_limit_is_504_not_a_count(
    client: TestClient, capsule_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.serve import aibom_check

    (capsule_dir / "01COMPLIANCE000000000001" / "aibom.json").write_text(_VALID_BOM)
    monkeypatch.setattr(aibom_check, "STATUS_TIMEOUT_S", 0.0)
    r = client.get("/api/aibom/status", headers=AUTH_HEADERS)
    assert r.status_code == 504, r.text
    assert "nova aibom status" in r.json()["detail"]


def test_aibom_state_stops_at_the_deadline_and_does_not_call_the_bom_invalid(
    capsule_dir: Path,
) -> None:
    from novafabric.serve.aibom_check import AibomDeadlineError, aibom_state

    run = capsule_dir / "01COMPLIANCE000000000001"
    (run / "aibom.json").write_text(_VALID_BOM)

    def over() -> None:
        raise AibomDeadlineError

    with pytest.raises(AibomDeadlineError):
        aibom_state(run, check=over)


def test_aibom_state_of_a_bom_whose_read_times_out_is_invalid(
    capsule_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.serve import aibom_check

    def read(*_: object, **__: object) -> str:
        raise TimeoutError("ETIMEDOUT")

    # A slow file system is not the request's time limit.
    monkeypatch.setattr(aibom_check, "read_required_capsule_member", read)
    assert aibom_check.aibom_state(capsule_dir / "01COMPLIANCE000000000001") == "invalid"


def test_aibom_status_runs_one_at_a_time(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    from novafabric.serve import app as app_module

    started, release = threading.Event(), threading.Event()

    def slow(capsule: Path, **_: object) -> str:
        started.set()
        release.wait(30)
        return "missing"

    monkeypatch.setattr(app_module, "coverage_state", slow)
    first: list[int] = []
    worker = threading.Thread(
        target=lambda: first.append(
            client.get("/api/aibom/status", headers=AUTH_HEADERS).status_code
        )
    )
    worker.start()
    try:
        assert started.wait(30)
        second = client.get("/api/aibom/status", headers=AUTH_HEADERS)
        assert second.status_code == 429, second.text
        assert second.headers["Retry-After"] == "1"
    finally:
        release.set()
        worker.join(30)
    assert first == [200]
    # The place is given back when the work ends.
    assert client.get("/api/aibom/status", headers=AUTH_HEADERS).status_code == 200


def test_aibom_status_counts_no_linked_capsule_directory_and_says_so(
    client: TestClient, capsule_dir: Path, tmp_path: Path
) -> None:
    from typer.testing import CliRunner

    from novafabric.cli.main import app

    run = capsule_dir / "01COMPLIANCE000000000001"
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "capsule.yaml").write_text((run / "capsule.yaml").read_text())
    (capsule_dir / "latest").symlink_to(run, target_is_directory=True)
    (capsule_dir / "pulled-in").symlink_to(elsewhere, target_is_directory=True)

    body = client.get("/api/aibom/status", headers=AUTH_HEADERS).json()
    result = CliRunner().invoke(
        app, ["aibom", "status", "--capsules-dir", str(capsule_dir)], env={"COLUMNS": "200"}
    )

    assert body["total_capsules"] == 1
    assert result.exit_code == 0, result.output
    assert "0/1" in result.output
    assert "2 linked capsule directories not counted" in result.output
