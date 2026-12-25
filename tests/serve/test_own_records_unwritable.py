"""A route that writes its own audit record, when the dashboard audit log cannot take it.

Before the action the log is checked, and nothing is done when it cannot be written.
A record that fails afterwards does not turn the answer into a 500: the caller would
repeat what was done. A credential is not handed out without its record, and access
is taken away whether or not the record can be written.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve import audit, token_store  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "own-record-token-0123456789abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
UNWRITABLE = "the dashboard audit log cannot be written, so nothing was done"
SENT = "Zebra-Sentence-Sent-By-The-Caller"
SPEC = (Path(__file__).parent.parent / "fixtures" / "valid_model.yaml").read_text()
WIDGET = {
    "$novafabricWidget": True,
    "version": 1,
    "id": "w1",
    "title": "Widget",
    "query": {"select": ["count()"], "group_by": ["status"], "since": "3650d"},
    "presentation": {"chart": "bar"},
}


class Call(NamedTuple):
    method: str
    url: str
    body: dict[str, Any] | None = None


def _yes(**body: Any) -> dict[str, Any]:
    return {"confirmed": True, **body}


def _view(client: TestClient) -> None:
    assert client.post("/api/views", headers=HEADERS, json={"name": "probe"}).status_code == 200


def _asset(client: TestClient) -> None:
    body = {"spec_yaml": SPEC, "confirmed": True}
    assert client.post("/api/assets", headers=HEADERS, json=body).json()["ok"]


def _role(client: TestClient) -> None:
    body = {"subject": "alice", "role": "writer"}
    assert client.post("/api/admin/roles", headers=HEADERS, json=body).status_code == 201


#: Calls that succeed, each with what has to exist before it.
CALLS: dict[str, tuple[Call, Callable[[TestClient], None] | None]] = {
    "view_save": (Call("POST", "/api/views", {"name": "probe"}), None),
    "view_delete": (Call("DELETE", "/api/views/probe"), _view),
    "register_asset": (Call("POST", "/api/assets", _yes(spec_yaml=SPEC)), None),
    "register_from_yaml": (
        Call("POST", "/api/assets/register-from-yaml", {"spec_yaml": SPEC}), None
    ),
    "unregister_asset": (Call("DELETE", "/api/assets/fraud-model/1.0.0"), _asset),
    "assign_role": (
        Call("POST", "/api/admin/roles", {"subject": "alice", "role": "writer"}), None
    ),
    "revoke_role": (Call("DELETE", "/api/admin/roles/alice/writer"), _role),
    "incident_open": (
        Call("POST", "/api/incidents", {"title": "t", "classification": "c"}), None
    ),
    "export": (Call("POST", "/api/compliance/export/foia", {"decision_ref": "d-1"}), None),
    "dashboard_apply": (Call("POST", "/api/dashboards/apply", {"document": WIDGET}), None),
}


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / "home" / ".novafabric").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home" / ".novafabric"))
    monkeypatch.setenv("NOVAFABRIC_VIEWS_DIR", str(tmp_path / "views"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(tmp_path / "audit.jsonl"))
    (tmp_path / "runs").mkdir()
    return tmp_path


def _client(home: Path) -> TestClient:
    return TestClient(
        create_app(
            token=TOKEN, capsule_dir=home / "runs", db_path=home / "r.db",
            static_dir=None, topology_enabled=True,
        ),
        raise_server_exceptions=False,
    )


def _send(client: TestClient, call: Call) -> Any:
    if call.body is None:
        return client.request(call.method, call.url, headers=HEADERS)
    return client.request(call.method, call.url, headers=HEADERS, json=call.body)


def _full(monkeypatch: pytest.MonkeyPatch) -> None:
    """The log opens, and then takes no record."""

    def append_line(*args: Any, **kwargs: Any) -> None:
        raise OSError(f"no space left for {SENT}")

    monkeypatch.setattr(audit, "append_line", append_line)


def _unopenable(home: Path) -> None:
    (home / "audit.jsonl").unlink(missing_ok=True)
    (home / "audit.jsonl").mkdir()  # a directory takes no record


@pytest.mark.parametrize("name", sorted(CALLS))
def test_an_action_whose_record_fails_answers_as_it_is(
    home: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, name: str
) -> None:
    call, before = CALLS[name]
    client = _client(home)
    if before:
        before(client)
    _full(monkeypatch)

    with caplog.at_level(logging.ERROR):
        answer = _send(client, call)

    assert answer.status_code in (200, 201), answer.text
    assert answer.json()["audit_recorded"] is False, answer.text
    assert "was not written" in caplog.text and SENT not in caplog.text


@pytest.mark.parametrize("name", sorted(CALLS))
def test_a_recorded_action_says_nothing_about_the_record(home: Path, name: str) -> None:
    call, before = CALLS[name]
    client = _client(home)
    if before:
        before(client)

    answer = _send(client, call)

    assert answer.status_code in (200, 201), answer.text
    assert "audit_recorded" not in answer.json(), answer.text


def test_a_log_that_cannot_be_opened_stops_the_action(home: Path) -> None:
    _unopenable(home)

    answer = _send(_client(home), CALLS["view_save"][0])

    assert (answer.status_code, answer.json()["detail"]) == (503, UNWRITABLE), answer.text
    assert not list((home / "views").rglob("*probe*"))


def _issued() -> list[dict[str, Any]]:
    return [r for r in token_store.load() if not r.get("revoked")]


@pytest.mark.parametrize(
    "call",
    [
        Call("POST", "/api/admin/tokens", _yes(label="x", scope="read")),
        Call("POST", "/api/topology/credential"),
    ],
    ids=["token", "viewer-credential"],
)
def test_a_credential_is_not_handed_out_without_its_record(
    home: Path, monkeypatch: pytest.MonkeyPatch, call: Call
) -> None:
    client = _client(home)
    _full(monkeypatch)

    answer = _send(client, call)

    assert answer.status_code == 503, answer.text
    assert "token" not in answer.json(), answer.text
    assert _issued() == []


@pytest.mark.parametrize("fail", ["append", "open"])
def test_a_token_is_revoked_even_when_that_cannot_be_recorded(
    home: Path, monkeypatch: pytest.MonkeyPatch, fail: str
) -> None:
    record = token_store.issue("x", "t" * 32, "read")
    client = _client(home)
    _full(monkeypatch) if fail == "append" else _unopenable(home)

    answer = _send(
        client, Call("DELETE", f"/api/admin/tokens/{record['fingerprint']}", _yes())
    )

    assert answer.status_code == 200, answer.text
    assert answer.json()["audit_recorded"] is False, answer.text
    assert _issued() == []


def test_a_role_is_revoked_even_when_the_log_cannot_be_opened(home: Path) -> None:
    client = _client(home)
    _role(client)
    _unopenable(home)

    answer = _send(client, CALLS["revoke_role"][0])

    assert answer.status_code == 200, answer.text
    assert answer.json()["audit_recorded"] is False, answer.text


def test_the_server_log_names_the_token_revoked_without_a_record(
    home: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    token = "t" * 32
    record = token_store.issue("x", token, "read")
    client = _client(home)
    _full(monkeypatch)

    with caplog.at_level(logging.ERROR):
        _send(client, Call("DELETE", f"/api/admin/tokens/{record['fingerprint']}", _yes()))

    assert record["fingerprint"] in caplog.text, caplog.text
    assert token not in caplog.text and record["token_digest"] not in caplog.text


@pytest.mark.parametrize("fail", ["append", "open"])
def test_the_server_log_names_the_role_revoked_without_a_record(
    home: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, fail: str
) -> None:
    client = _client(home)
    _role(client)
    _full(monkeypatch) if fail == "append" else _unopenable(home)

    with caplog.at_level(logging.ERROR):
        _send(client, CALLS["revoke_role"][0])

    assert '"subject": "alice"' in caplog.text and '"role": "writer"' in caplog.text, caplog.text


def test_the_server_log_masks_a_credential_in_a_subject(
    home: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    secret = "hunter2" + "-Zq9xK"
    subject = f"password={secret}"
    client = _client(home)
    body = {"subject": subject, "role": "writer"}
    assert client.post("/api/admin/roles", headers=HEADERS, json=body).status_code == 201
    _full(monkeypatch)

    with caplog.at_level(logging.ERROR):
        answer = _send(client, Call("DELETE", f"/api/admin/roles/{subject}/writer"))

    assert answer.status_code == 200, answer.text
    assert secret not in caplog.text and "subject_ref" in caplog.text, caplog.text


def test_the_server_log_names_a_viewer_token_revoked_at_sign_out_without_a_record(
    home: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from novafabric.serve import browser_session

    record = token_store.issue("probe", "v" * 32, "read", ttl_s=900)

    class SignIn:
        subject = "fp-viewer"
        viewer_tokens = {record["token_digest"]: 0.0}

    _full(monkeypatch)
    with caplog.at_level(logging.WARNING):
        browser_session._revoke_viewer_tokens(SignIn())  # type: ignore[arg-type]

    assert _issued() == []
    assert record["fingerprint"] in caplog.text, caplog.text


def test_an_answer_with_its_own_status_is_marked(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.responses import JSONResponse

    from novafabric.serve.mutation_audit import _unrecorded

    marked = _unrecorded(JSONResponse(status_code=201, content={"score": 1}, headers={"x-a": "b"}))

    assert (marked.status_code, marked.headers["x-a"]) == (201, "b")
    assert bytes(marked.body) == b'{"score":1,"audit_recorded":false}'
    assert marked.headers["content-length"] == str(len(marked.body))


def test_an_append_outside_a_recorded_call_still_raises(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _full(monkeypatch)

    with pytest.raises(OSError):
        audit.append(action="x", args={}, cli_equivalent="", actor_token_fp="f")
