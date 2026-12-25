"""``POST /api/incidents`` and ``POST /api/incidents/{id}/transition`` are audited.

Both are ``operate``-scoped state changes. The other Layer B mutations (asset
registration, promotion, rollback, role changes) leave a dashboard-audit record;
these two left none, so an incident opened or advanced
from the dashboard was invisible in ``/api/audit``. Each authorised call now
writes exactly one record (ids, severity and from -> to status, never the title
or classification). A caller without ``operate`` is refused by the authz
dependency before the handler runs, and the only line written is that
dependency's own ``authz.denied`` record.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve import audit, token_store  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

SERVER_TOKEN = "incident-audit-server-token-0123456789"
HEADERS = {"host": "127.0.0.1:4321"}
AUTH_HEADERS = {**HEADERS, "Authorization": f"Bearer {SERVER_TOKEN}"}
TITLE = "Agent called the payments tool with a customer's card number"
CLASSIFICATION = "unauthorized_tool_use"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Isolate the incident store, issued tokens and the audit log."""
    h = tmp_path / "home"
    (h / ".novafabric").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: h))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(h / ".novafabric"))
    monkeypatch.setenv(
        "NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(h / ".novafabric" / "audit.jsonl")
    )
    yield h


@pytest.fixture
def client(tmp_path: Path, home: Path) -> Iterator[TestClient]:
    capsules = tmp_path / "runs"
    capsules.mkdir()
    app = create_app(
        token=SERVER_TOKEN,
        capsule_dir=capsules,
        db_path=tmp_path / "registry.db",
        static_mounted_by_caller=True,
    )
    with TestClient(app) as c:
        yield c


def _records() -> list[dict[str, object]]:
    path = Path(audit.__dict__["_path"]())
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _incident_records() -> list[dict[str, object]]:
    return [r for r in _records() if str(r.get("action", "")).startswith("incident_")]


def _open(client: TestClient, token: str = SERVER_TOKEN, **extra: object) -> object:
    body = {
        "title": TITLE,
        "classification": CLASSIFICATION,
        "severity": "high",
        "run_ids": ["run-abc123"],
        **extra,
    }
    return client.post("/api/incidents", headers={**HEADERS, "Authorization": f"Bearer {token}"}, json=body)


def test_opening_an_incident_writes_exactly_one_audit_record(client: TestClient) -> None:
    r = _open(client)
    assert r.status_code == 200, r.text
    incident_id = r.json()["incident"]["id"]

    (record,) = _incident_records()
    assert record["action"] == "incident_open"
    assert record["result"] == "ok"
    assert record["resource"] == f"incident:{incident_id}"
    assert record["args"] == {"severity": "high", "run_id_count": 1}
    assert record["current"] == {"status": "open"}
    assert record["prior"] is None
    assert record["cli_equivalent"].startswith("nova incident open --title ")
    assert record["actor_token_fp"]
    assert SERVER_TOKEN not in json.dumps(record)


def test_the_record_never_carries_the_incident_free_text(client: TestClient) -> None:
    _open(client)
    text = json.dumps(_incident_records())
    assert TITLE not in text
    assert CLASSIFICATION not in text


def test_a_transition_writes_one_record_with_from_and_to(client: TestClient) -> None:
    incident_id = _open(client).json()["incident"]["id"]  # type: ignore[attr-defined]
    r = client.post(
        f"/api/incidents/{incident_id}/transition",
        headers=AUTH_HEADERS,
        json={"to_status": "reported"},
    )
    assert r.json()["ok"] is True, r.text

    transitions = [r for r in _incident_records() if r["action"] == "incident_transition"]
    assert len(transitions) == 1
    record = transitions[0]
    assert record["result"] == "ok"
    assert record["resource"] == f"incident:{incident_id}"
    assert record["args"] == {"incident_id": incident_id, "to_status": "reported"}
    assert record["prior"] == {"status": "open"}
    assert record["current"] == {"status": "reported"}
    assert record["redaction"]["applied"] is True  # type: ignore[index]


def test_a_refused_backward_transition_is_audited_as_an_error(client: TestClient) -> None:
    incident_id = _open(client).json()["incident"]["id"]  # type: ignore[attr-defined]
    url = f"/api/incidents/{incident_id}/transition"
    client.post(url, headers=AUTH_HEADERS, json={"to_status": "closed"})
    r = client.post(url, headers=AUTH_HEADERS, json={"to_status": "reported"})
    assert r.status_code == 409

    transitions = [r for r in _incident_records() if r["action"] == "incident_transition"]
    assert [t["result"] for t in transitions] == ["ok", "error"]
    assert "current" not in transitions[1]


def test_an_invalid_status_is_a_422_with_one_error_record(client: TestClient) -> None:
    incident_id = _open(client).json()["incident"]["id"]  # type: ignore[attr-defined]
    r = client.post(
        f"/api/incidents/{incident_id}/transition",
        headers=AUTH_HEADERS,
        json={"to_status": "<script>"},
    )
    assert r.status_code == 422
    transitions = [r for r in _incident_records() if r["action"] == "incident_transition"]
    assert len(transitions) == 1
    assert transitions[0]["result"] == "error"
    assert "<script>" not in json.dumps(transitions[0])


def test_a_missing_title_is_a_422_with_one_error_record(client: TestClient) -> None:
    r = client.post(
        "/api/incidents",
        headers=AUTH_HEADERS,
        json={"classification": CLASSIFICATION},
    )
    assert r.status_code == 422
    (record,) = _incident_records()
    assert record["result"] == "error"
    assert record["error"] == "title is required"


@pytest.mark.parametrize("path", ["/api/incidents", "/api/incidents/inc-000000000000/transition"])
def test_a_read_scoped_caller_is_refused_and_only_the_denial_is_written(
    client: TestClient, path: str
) -> None:
    secret = "issued-read-incident-token-abcdefghijklmnop"
    token_store.issue("test-read", secret, "read")
    r = client.post(
        f"{path}",
        headers={**HEADERS, "Authorization": f"Bearer {secret}"},
        json={"title": TITLE, "classification": CLASSIFICATION, "to_status": "reported"},
    )
    assert r.status_code == 403
    assert _incident_records() == []
    denials = [r for r in _records() if r.get("action") == "authz.denied"]
    assert len(denials) == 1
    assert denials[0]["required_scope"] == "operate"
    assert denials[0]["held_scope"] == "read"


def test_the_list_says_whether_this_credential_may_open_an_incident(client: TestClient) -> None:
    """The dashboard disables "Open incident" up front instead of meeting a 403."""
    r = client.get("/api/incidents", headers=AUTH_HEADERS)
    assert r.json()["open_access"] == {
        "required_scope": "operate",
        "held_scope": "admin",
        "permitted": True,
    }

    secret = "issued-read-list-token-abcdefghijklmnop"
    token_store.issue("test-read-list", secret, "read")
    r = client.get("/api/incidents", headers={**HEADERS, "Authorization": f"Bearer {secret}"})
    assert r.status_code == 200
    assert r.json()["open_access"] == {
        "required_scope": "operate",
        "held_scope": "read",
        "permitted": False,
    }


def test_the_list_is_never_reused_across_credentials(client: TestClient) -> None:
    """``open_access`` depends on the token, so the browser must revalidate and key on it."""
    r = client.get("/api/incidents", headers={**HEADERS, "authorization": f"Bearer {SERVER_TOKEN}"})
    assert r.status_code == 200
    assert r.headers["Cache-Control"] == "private, max-age=0"
    # Other middleware may add its own Vary tokens (CORS adds Origin).
    assert "Authorization" in [v.strip() for v in r.headers["Vary"].split(",")]
    etag = r.headers["ETag"]

    # The conditional GET still works, with the same headers on the 304.
    again = client.get(
        "/api/incidents",
        headers={**HEADERS, "authorization": f"Bearer {SERVER_TOKEN}", "If-None-Match": etag},
    )
    assert again.status_code == 304
    assert again.headers["Cache-Control"] == "private, max-age=0"
    assert "Authorization" in [v.strip() for v in again.headers["Vary"].split(",")]

    # Another credential gets another body, so its own ETag: never the admin's 304.
    secret = "issued-read-vary-token-abcdefghijklmnop"
    token_store.issue("test-read-vary", secret, "read")
    other = client.get(
        "/api/incidents",
        headers={**HEADERS, "authorization": f"Bearer {secret}", "If-None-Match": etag},
    )
    assert other.status_code == 200
    assert other.json()["open_access"]["permitted"] is False


def _transition(client: TestClient, incident_id: str, **body: object) -> object:
    return client.post(
        f"/api/incidents/{incident_id}/transition", headers=AUTH_HEADERS, json=body
    )


def test_a_transition_from_a_state_that_has_moved_is_a_409(client: TestClient) -> None:
    incident_id = _open(client).json()["incident"]["id"]  # type: ignore[attr-defined]
    first = _transition(client, incident_id, to_status="reported", from_status="open")
    assert first.status_code == 200, first.text  # type: ignore[attr-defined]

    second = _transition(client, incident_id, to_status="closed", from_status="open")
    assert second.status_code == 409  # type: ignore[attr-defined]
    assert "is reported, not open" in second.json()["detail"]  # type: ignore[attr-defined]
    held = client.get(f"/api/incidents/{incident_id}", headers=AUTH_HEADERS).json()
    assert held["incident"]["status"] == "reported"
    transitions = [r for r in _incident_records() if r["action"] == "incident_transition"]
    assert [t["result"] for t in transitions] == ["ok", "error"]


def test_an_unknown_incident_is_a_404(client: TestClient) -> None:
    r = _transition(client, "inc-000000000000", to_status="reported")
    assert r.status_code == 404  # type: ignore[attr-defined]


def test_an_unknown_from_status_is_a_422(client: TestClient) -> None:
    incident_id = _open(client).json()["incident"]["id"]  # type: ignore[attr-defined]
    r = _transition(client, incident_id, to_status="reported", from_status="archived")
    assert r.status_code == 422  # type: ignore[attr-defined]


def test_the_history_names_the_actor_the_audit_log_names(client: TestClient) -> None:
    incident_id = _open(client).json()["incident"]["id"]  # type: ignore[attr-defined]
    r = _transition(client, incident_id, to_status="reported")
    (entry,) = r.json()["incident"]["history"]  # type: ignore[attr-defined]
    (record,) = [x for x in _incident_records() if x["action"] == "incident_transition"]
    assert entry["actor"] == record["actor_token_fp"]
    assert SERVER_TOKEN not in json.dumps(entry)
