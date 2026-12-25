"""A refused or failed call of a route that writes its own records leaves exactly one record.

One case per route of ``test_every_mutation_is_audited.WRITES_ITS_OWN``, over HTTP. A case
either sends a request the route refuses, or makes something the handler calls fail.
"""

from __future__ import annotations

import asyncio
import importlib
import json
from pathlib import Path
from typing import Any, NamedTuple

import pytest

pytest.importorskip("fastapi")

from fastapi import Depends, FastAPI  # noqa: E402
from fastapi.responses import JSONResponse  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve import audit, refusal_descriptions  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from serve.test_every_mutation_is_audited import WRITES_ITS_OWN  # noqa: E402

TOKEN = "refusal-token-0123456789abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
SENT = "Zebra-Sentence-Sent-By-The-Caller"
SPEC = "name: probe\nversion: 1.0.0\n"


class Refusal(NamedTuple):
    action: str
    url: str
    body: dict[str, Any] | None = None
    #: ``module:name`` of something the handler calls, made to raise ``OSError``.
    breaks: str = ""


def _yes(**body: Any) -> dict[str, Any]:
    return {"confirmed": True, **body}


REFUSALS: dict[str, Refusal] = {
    "POST /api/admin/rebuild-metadata-db": Refusal(
        "rebuild_metadata_db", "/api/admin/rebuild-metadata-db", _yes(prefix=5)
    ),
    "POST /api/admin/roles": Refusal(
        "assign_role", "/api/admin/roles", {"subject": "pat", "role": "no-such-role"}
    ),
    "DELETE /api/admin/roles/{subject}/{role}": Refusal(
        "revoke_role", "/api/admin/roles/pat/admin",
        breaks="novafabric.server.rbac_store:get_roles",
    ),
    "POST /api/admin/tokens": Refusal(
        "issue_token", "/api/admin/tokens", _yes(scope="no-such-scope")
    ),
    "DELETE /api/admin/tokens/{fingerprint}": Refusal(
        "revoke_token", "/api/admin/tokens/no-such-token"
    ),
    "POST /api/assets": Refusal(
        "register_asset", "/api/assets", _yes(spec_yaml=SPEC),
        breaks="novafabric.spec.validator:validate_spec",
    ),
    "POST /api/assets/register-from-yaml": Refusal(
        "register_asset", "/api/assets/register-from-yaml", {"spec_yaml": 5}
    ),
    "POST /api/assets/{asset_id}/approve": Refusal(
        "approve_asset", "/api/assets/no-such-asset/approve", _yes(role="reviewer"),
        breaks="novafabric.registry.store:get_connection",
    ),
    "POST /api/assets/{asset_id}/eval": Refusal(
        "eval_asset", "/api/assets/no-such-asset/eval", _yes()
    ),
    "POST /api/assets/{asset_id}/promote": Refusal(
        "promote_asset", "/api/assets/no-such-asset/promote", _yes(to_status="staging")
    ),
    "POST /api/assets/{name}/rollback": Refusal(
        "rollback_asset", "/api/assets/probe/rollback", _yes(),
        breaks="novafabric.registry.service:rollback_asset",
    ),
    "DELETE /api/assets/{name}/{version}": Refusal(
        "unregister_asset", "/api/assets/probe/1.0.0"
    ),
    "POST /api/assets/{name}/{version}/eval": Refusal(
        "eval_asset", "/api/assets/probe/1.0.0/eval", _yes()
    ),
    "POST /api/assets/{name}/{version}/promote": Refusal(
        "promote_asset", "/api/assets/probe/1.0.0/promote", _yes(to_status="no-such-status")
    ),
    "POST /api/compliance/erasure/request": Refusal(
        "erasure_request", "/api/compliance/erasure/request", _yes(subject_id=" ")
    ),
    "POST /api/compliance/export/{kind}": Refusal(
        "export_foia", "/api/compliance/export/foia", {SENT: 1}
    ),
    "POST /api/dashboards/apply": Refusal("dashboard_apply", "/api/dashboards/apply", {}),
    "POST /api/evidence/cart/export": Refusal(
        "evidence_cart_export", "/api/evidence/cart/export", _yes(items=[])
    ),
    "POST /api/evidence/{run_id}": Refusal(
        "export_evidence", "/api/evidence/no-such-run", _yes()
    ),
    "POST /api/incidents": Refusal("incident_open", "/api/incidents", {}),
    "POST /api/incidents/{incident_id}/transition": Refusal(
        "incident_transition", "/api/incidents/no-such/transition", {"to_status": "no-such"}
    ),
    "DELETE /api/runs/{run_id}": Refusal("capsule_delete_refused", "/api/runs/no-such-run"),
    "POST /api/runs/{run_id}/export-system-card": Refusal(
        "export_system_card", "/api/runs/no-such-run/export-system-card"
    ),
    "POST /api/runs/{run_id}/redact": Refusal(
        "redact", "/api/runs/no-such-run/redact", _yes()
    ),
    "POST /api/runs/{run_id}/replay/dry-run": Refusal(
        "dry_run_replay", "/api/runs/no-such-run/replay/dry-run", _yes()
    ),
    "POST /api/runs/{run_id}/replay/exact": Refusal(
        "exact_replay", "/api/runs/no-such-run/replay/exact", _yes()
    ),
    "POST /api/runs/{run_id}/replay/forensic": Refusal(
        "forensic_replay", "/api/runs/no-such-run/replay/forensic", _yes()
    ),
    "POST /api/runs/{run_id}/replay/semantic": Refusal(
        "semantic_replay", "/api/runs/no-such-run/replay/semantic", _yes()
    ),
    "POST /api/runs/{run_id}/scores": Refusal(
        "score_submit", "/api/runs/no-such-run/scores", {"name": "quality"}
    ),
    "POST /api/seal/{capsule_id}/bypass": Refusal(
        "seal_bypass", "/api/seal/no-such-run/bypass", {"reason": "short", "key_pem": SENT}
    ),
    "POST /api/topology/credential": Refusal(
        "issue_topology_credential", "/api/topology/credential",
        breaks="novafabric.serve.token_store:issue",
    ),
    "POST /api/views": Refusal(
        "view_save", "/api/views", {"name": "probe", "status": SENT}
    ),
    "DELETE /api/views/{view_id}": Refusal("view_delete", "/api/views/no-such-view"),
}


@pytest.fixture()
def audit_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_VIEWS_DIR", str(tmp_path / "views"))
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


def _records(audit_file: Path) -> list[dict[str, Any]]:
    lines = audit_file.read_text().splitlines() if audit_file.exists() else []
    return [json.loads(line) for line in lines]


def _send(tmp_path: Path, route: str, case: Refusal, body: dict[str, Any] | None) -> Any:
    method = route.split(" ", 1)[0]
    client = _client(tmp_path)
    if body is None:
        return client.request(method, case.url, headers=HEADERS)
    return client.request(method, case.url, headers=HEADERS, json=body)


def test_every_route_that_writes_its_own_record_has_a_refusal_case() -> None:
    assert set(REFUSALS) == set(WRITES_ITS_OWN)


@pytest.mark.parametrize("route", sorted(REFUSALS))
def test_a_refused_call_leaves_one_record(
    tmp_path: Path, audit_file: Path, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    case = REFUSALS[route]
    if case.breaks:
        module, name = case.breaks.split(":")

        def fail(*args: Any, **kwargs: Any) -> Any:
            raise OSError(SENT)

        monkeypatch.setattr(importlib.import_module(module), name, fail)

    answer = _send(tmp_path, route, case, case.body)

    failed = answer.status_code >= 400 or answer.json().get("ok") is False
    assert failed, answer.text
    records = _records(audit_file)
    assert [r["action"] for r in records] == [case.action], (answer.text, records)
    (record,) = records
    assert record["result"] in ("error", "refused") and record["error"], record
    written = audit_file.read_text()
    assert SENT not in written
    assert TOKEN[:8] not in written


@pytest.mark.parametrize(
    "route", sorted(r for r, c in REFUSALS.items() if c.body and "confirmed" in c.body)
)
def test_an_unconfirmed_call_records_nothing(
    tmp_path: Path, audit_file: Path, route: str
) -> None:
    case = REFUSALS[route]
    body = {k: v for k, v in (case.body or {}).items() if k != "confirmed"}
    assert _send(tmp_path, route, case, body).status_code == 400
    assert _records(audit_file) == []


@pytest.mark.parametrize(
    ("action", "method", "url", "body"),
    [
        ("issue_token", "POST", "/api/admin/tokens", _yes(label="ci")),
        ("assign_role", "POST", "/api/admin/roles", {"subject": "pat", "role": "reader"}),
        ("view_save", "POST", "/api/views", {"name": "probe"}),
        ("issue_topology_credential", "POST", "/api/topology/credential", None),
    ],
)
def test_a_call_that_succeeds_is_still_recorded_once(
    tmp_path: Path, audit_file: Path, action: str, method: str, url: str,
    body: dict[str, Any] | None,
) -> None:
    answer = _client(tmp_path).request(method, url, headers=HEADERS, json=body)

    assert answer.status_code < 400, answer.text
    assert [(r["action"], r["result"]) for r in _records(audit_file)] == [(action, "ok")]


def test_the_backstop_adds_only_what_the_handler_left_out(
    tmp_path: Path, audit_file: Path
) -> None:
    from novafabric.serve.mutation_audit import refusal_recorder

    app = FastAPI()
    record_refusal = refusal_recorder(lambda: "fp-test")

    def append(action: str) -> None:
        audit.append(action=action, args={}, cli_equivalent="", actor_token_fp="h")

    @app.post("/probe/{how}")
    @record_refusal("probe", lambda call: ({"how": call["how"]}, "nova probe"))
    async def probe(how: str, who: str = Depends(lambda: "x")) -> Any:
        if how == "recorded-on-a-thread":
            await asyncio.to_thread(append, "probe")
        if how == "denied":
            append("authz.denied")
        if how == "unrelated":
            append("other_action")
        if how == "answered":
            return JSONResponse(status_code=409, content={"error": "busy"})
        if how == "said-no":
            return {"ok": False, "error": "nothing to do"}
        if how == "fine":
            return {"ok": True}
        raise RuntimeError(SENT)

    client = TestClient(app, raise_server_exceptions=False)

    def recorded(how: str) -> list[tuple[str, str, str | None]]:
        audit_file.unlink(missing_ok=True)
        client.post(f"/probe/{how}")
        return [(r["action"], r["result"], r.get("error")) for r in _records(audit_file)]

    assert recorded("crash") == [("probe", "error", "RuntimeError")]
    assert recorded("recorded-on-a-thread") == [("probe", "ok", None)]
    assert recorded("denied") == [("authz.denied", "ok", None)]
    assert recorded("unrelated") == [
        ("other_action", "ok", None), ("probe", "error", "RuntimeError")
    ]
    assert recorded("answered") == [("probe", "error", "busy")]
    assert recorded("said-no") == [("probe", "error", "nothing to do")]
    assert recorded("fine") == []


def test_a_record_that_cannot_be_written_leaves_the_refusal_as_it_is(
    tmp_path: Path, audit_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(**kwargs: Any) -> Any:
        raise OSError("no space left")

    monkeypatch.setattr(audit, "append", full)
    answer = _client(tmp_path).request("DELETE", "/api/views/no-such-view", headers=HEADERS)
    assert answer.status_code == 404, answer.text


def test_a_viewer_token_that_cannot_be_revoked_is_recorded(
    audit_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.serve import browser_session, token_store

    record = token_store.issue("probe", "v" * 32, "read", ttl_s=900)

    def fail(digest: str) -> bool:
        raise OSError(SENT)

    monkeypatch.setattr(token_store, "revoke_digest", fail)

    class SignIn:
        subject = "fp-viewer"
        viewer_tokens = {record["token_digest"]: 0.0}

    browser_session._revoke_viewer_tokens(SignIn())  # type: ignore[arg-type]

    (entry,) = _records(audit_file)
    assert (entry["action"], entry["result"], entry["error"]) == (
        "revoke_topology_credential", "error", "OSError"
    )
    assert entry["args"] == {"fingerprint": record["fingerprint"]}


def test_a_nested_value_of_a_refused_call_is_not_copied_into_its_record() -> None:
    """Each text of a record is redacted on the event loop: a caller must not choose how many."""
    args, _ = refusal_descriptions.approve({"asset_id": "a", "body": {"role": ["x"] * 9}})
    assert args["role"] is None
    args, _ = refusal_descriptions.save_view({"body": {"name": {"deep": "x"}, "overwrite": True}})
    assert args == {"overwrite": True}
