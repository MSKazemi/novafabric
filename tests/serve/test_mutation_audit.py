"""Each call of a state-changing route leaves one dashboard-audit record, also when refused."""

from __future__ import annotations

import json
import shlex
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi import Depends, FastAPI, HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "mutation-token-0123456789abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
RUN = {"run_id": "no-such-run"}

# (action, path, body)
CASES: list[tuple[str, str, dict[str, Any]]] = [
    ("reindex_runs", "/api/admin/reindex-runs", {"confirmed": True}),
    ("capsule_migrate", "/api/capsule-migrate", {"source": "gone", "output": "out"}),
    ("ingest_capsule", "/api/ingest-capsule", {"all": True}),
    ("lineage_import", "/api/lineage/import", {"capsule_path": "no-such-run"}),
    ("kg_init", "/api/kg/init", {}),
    ("kg_ingest", "/api/kg/ingest", {"capsule_path": "no-such-run"}),
    ("kg_ingest_all", "/api/kg/ingest-all", {}),
    ("kg_alias_register", "/api/kg/aliases",
     {"alias": "Alice Example", "canonical": "alice-canonical", "entity_type": "agent"}),
    ("kg_entity_approve", "/api/kg/entity-queue/item-1/approve", {"canonical": "alice"}),
    ("kg_entity_reject", "/api/kg/entity-queue/item-1/reject", {}),
    ("policy_sign", "/api/policy/sign",
     {"key_path": "my-signing.pem", "cert_path": "my-signing.crt",
      "proposer_subjects": ["pat@example.org"], "approver_subjects": ["sam@example.org"]}),
    ("ratchet_init", "/api/seal/ratchet/init", {"node_id": "node-a"}),
    ("ratchet_rotate", "/api/seal/ratchet/rotate", {"node_id": "node-a", "confirmed": True}),
    ("sigstore_sign", "/api/seal/sigstore/sign", {"capsule_id": "no-such-run"}),
    ("topology_seed", "/api/topology/seed", {}),
    ("aibom_generate", "/api/aibom/generate", RUN),
    ("export_aibom", "/api/compliance/export/aibom", RUN),
    ("export_c2pa", "/api/compliance/export/c2pa", RUN),
    ("export_hipaa_proof", "/api/compliance/export/hipaa-proof", RUN),
    ("export_nist_rmf", "/api/compliance/export/nist-rmf", RUN),
    ("export_rocrate", "/api/compliance/export/rocrate", RUN),
    ("export_ropa", "/api/compliance/export/ropa",
     {**RUN, "controller_name": "Example Ltd", "controller_contact": "dpo@example.org"}),
    ("export_audit_bundle", "/api/compliance/audit/bundle", {"profile": "no-such-profile"}),
    ("export_examiner", "/api/compliance/examiner/bagit", RUN),
    ("export_euaiact", "/api/compliance/euaiact/export", {"from_date": "not-a-date"}),
    ("export_prov", "/api/lineage/export-prov", RUN),
]


@pytest.fixture()
def audit_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(tmp_path / "audit.jsonl"))
    (tmp_path / "runs").mkdir()
    return tmp_path / "audit.jsonl"


def _client(tmp_path: Path) -> TestClient:
    return TestClient(
        create_app(
            token=TOKEN, capsule_dir=tmp_path / "runs", db_path=tmp_path / "r.db",
            static_dir=None, topology_enabled=True,
        ),
        raise_server_exceptions=False,
    )


def _records(audit_file: Path, action: str) -> list[dict[str, Any]]:
    lines = audit_file.read_text().splitlines() if audit_file.exists() else []
    return [r for r in map(json.loads, lines) if r["action"] == action]


@pytest.mark.parametrize(("action", "path", "body"), CASES, ids=[c[0] for c in CASES])
def test_a_call_leaves_one_record_with_its_outcome(
    tmp_path: Path, audit_file: Path, action: str, path: str, body: dict[str, Any]
) -> None:
    answer = _client(tmp_path).post(path, headers=HEADERS, json=body)

    (record,) = _records(audit_file, action)
    failed = answer.status_code >= 400 or answer.json().get("ok") is False
    assert record["result"] == ("error" if failed else "ok"), answer.text
    assert bool(record.get("error")) is failed
    assert record["actor_token_fp"] and TOKEN[:8] not in record["actor_token_fp"]
    written = audit_file.read_text()
    for private in ("Alice", "alice-canonical", "my-signing", "@example.org", "Example Ltd"):
        assert private not in written


@pytest.mark.parametrize(
    ("action", "path", "body"),
    [
        ("reindex_runs", "/api/admin/reindex-runs", {}),
        ("ratchet_rotate", "/api/seal/ratchet/rotate", {"node_id": "node-a"}),
    ],
)
def test_an_unconfirmed_request_is_not_an_attempt(
    tmp_path: Path, audit_file: Path, action: str, path: str, body: dict[str, Any]
) -> None:
    assert _client(tmp_path).post(path, headers=HEADERS, json=body).status_code == 400
    assert _records(audit_file, action) == []


def test_an_export_that_succeeds_names_its_run(tmp_path: Path, audit_file: Path) -> None:
    run = tmp_path / "runs" / "run-1"
    run.mkdir(parents=True, exist_ok=True)
    (run / "capsule.yaml").write_text("run_id: run-1\nstatus: success\n")
    answer = _client(tmp_path).post(
        "/api/compliance/export/aibom", headers=HEADERS, json={"run_id": "run-1"}
    )
    assert answer.status_code == 200, answer.text
    (record,) = _records(audit_file, "export_aibom")
    assert (record["result"], record["args"]) == ("ok", {"run_id": "run-1"})
    assert record["cli_equivalent"] == shlex.join(["nova", "export-aibom", str(run)])


def test_an_unexpected_error_is_recorded_by_its_type_only(
    tmp_path: Path, audit_file: Path
) -> None:
    from novafabric.serve.mutation_audit import mutation_recorder

    app = FastAPI()
    record_call = mutation_recorder(lambda: "fp-test")

    @app.post("/probe/{item}")
    @record_call("probe", lambda call: ({"item": call["item"]}, ["nova", "probe", call["item"]]))
    async def probe(item: str, fail: str = "", who: str = Depends(lambda: "x")) -> dict[str, Any]:
        if fail == "refused":
            raise HTTPException(status_code=409, detail="already done")
        if fail == "crash":
            raise RuntimeError("secret value in a message")
        return {"ok": True}

    client = TestClient(app, raise_server_exceptions=False)
    assert client.post("/probe/a b").status_code == 200
    assert client.post("/probe/c?fail=refused").status_code == 409
    assert client.post("/probe/d?fail=crash").status_code == 500

    done, refused, crashed = _records(audit_file, "probe")
    assert (done["result"], done["cli_equivalent"]) == ("ok", "nova probe 'a b'")
    assert done["actor_token_fp"] == "fp-test"
    assert (refused["result"], refused["error"]) == ("error", "already done")
    assert (crashed["result"], crashed["error"]) == ("error", "RuntimeError")
    assert "secret value" not in audit_file.read_text()
