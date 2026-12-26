"""Single-use download tickets for Evidence Bundles, and the ``?token=`` refusal.

Retiring the query-string token on plain HTTP routes (RFC 6750 §2.3, §5.3: a URL
lands in history, logs and Referer). A browser download cannot send a header, so
the dashboard mints a ticket with the header and navigates with ``?ticket=``.
Phase 1 flagged ``?token=`` with a ``Deprecation`` header; phase 2 (ADR-0228)
refuses a request whose only credential is ``?token=`` with a 401 that says so
(RFC 6750 §3 ``invalid_request``) and counts it. The SSE stream routes are exempt.
"""

from __future__ import annotations

import asyncio
import io
import logging
import zipfile
from contextlib import suppress
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve import download_tickets as dt  # noqa: E402
from novafabric.serve.app import (  # noqa: E402
    QUERY_TOKEN_REFUSED,
    create_app,
)
from novafabric.serve.authz import ROUTE_SCOPES, Scope  # noqa: E402

TOKEN = "download-ticket-test-token-0123456789"
LOCAL = {"host": "127.0.0.1:4321"}
BEARER = {**LOCAL, "authorization": f"Bearer {TOKEN}"}
INVALID_REQUEST = 'Bearer error="invalid_request"'
BUNDLE = "bundle-one"
OTHER = "bundle-two"


def _write_bundle(evidence_dir: Path, bundle_id: str) -> None:
    with zipfile.ZipFile(evidence_dir / f"{bundle_id}.zip", "w") as zf:
        zf.writestr("manifest.json", '{"run_id": "%s"}' % bundle_id)


@pytest.fixture()
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    evidence_dir = tmp_path / "evidence"
    evidence_dir.mkdir()
    _write_bundle(evidence_dir, BUNDLE)
    _write_bundle(evidence_dir, OTHER)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_EVIDENCE_DIR", str(evidence_dir))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", str(tmp_path / "no-such-novaseal.yaml"))
    capsules = tmp_path / "runs"
    capsules.mkdir()
    return create_app(token=TOKEN, capsule_dir=capsules, db_path=tmp_path / "r.db")


@pytest.fixture()
def client(app: Any) -> TestClient:
    return TestClient(app)


def _mint(client: TestClient, bundle_id: str = BUNDLE) -> dict[str, Any]:
    r = client.post(f"/api/evidence/{bundle_id}/download-ticket", headers=BEARER)
    assert r.status_code == 200, r.text
    return r.json()


def _download(client: TestClient, bundle_id: str, ticket: str) -> Any:
    return client.get(
        f"/api/evidence/{bundle_id}/download", params={"ticket": ticket}, headers=LOCAL
    )


# ---------------------------------------------------------------------------
# Route
# ---------------------------------------------------------------------------


def test_mint_then_download_with_the_ticket(client: TestClient) -> None:
    body = _mint(client)
    assert body["bundle_id"] == BUNDLE
    assert body["expires_in"] == 60
    assert len(body["ticket"]) >= 40
    assert body["download_url"] == f"/api/evidence/{BUNDLE}/download?ticket={body['ticket']}"

    r = client.get(body["download_url"], headers=LOCAL)
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "application/zip"
    assert r.headers["cache-control"] == "private, no-store"
    assert "deprecation" not in r.headers
    with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
        assert "manifest.json" in zf.namelist()


def test_the_ticket_response_is_not_cacheable(client: TestClient) -> None:
    r = client.post(f"/api/evidence/{BUNDLE}/download-ticket", headers=BEARER)
    assert r.headers["cache-control"] == "private, no-store"


def test_a_used_ticket_is_refused(client: TestClient) -> None:
    ticket = _mint(client)["ticket"]
    assert _download(client, BUNDLE, ticket).status_code == 200
    again = _download(client, BUNDLE, ticket)
    assert again.status_code == 401
    assert again.json()["detail"] == "invalid or expired download ticket"


def test_an_expired_ticket_is_refused(app: Any, client: TestClient) -> None:
    store = app.state.download_tickets
    now = [1000.0]
    store.clock = lambda: now[0]
    ticket = _mint(client)["ticket"]
    now[0] += 60.0
    assert _download(client, BUNDLE, ticket).status_code == 401


def test_a_ticket_just_inside_its_lifetime_works(app: Any, client: TestClient) -> None:
    store = app.state.download_tickets
    now = [1000.0]
    store.clock = lambda: now[0]
    ticket = _mint(client)["ticket"]
    now[0] += 59.0
    assert _download(client, BUNDLE, ticket).status_code == 200


def test_a_ticket_for_another_bundle_is_refused_and_spent(client: TestClient) -> None:
    ticket = _mint(client, OTHER)["ticket"]
    wrong = _download(client, BUNDLE, ticket)
    assert wrong.status_code == 403
    assert "another bundle" in wrong.json()["detail"]
    # Consumed by the wrong attempt: no retry against the right bundle.
    assert _download(client, OTHER, ticket).status_code == 401


def test_an_unknown_ticket_is_refused(client: TestClient) -> None:
    assert _download(client, BUNDLE, "not-a-ticket").status_code == 401
    assert _download(client, BUNDLE, "x" * 5000).status_code == 401


def test_a_ticket_opens_only_the_download_route(client: TestClient) -> None:
    ticket = _mint(client)["ticket"]
    r = client.get(f"/api/evidence/{BUNDLE}", params={"ticket": ticket}, headers=LOCAL)
    assert r.status_code == 401
    # Still unused: the detail route never looked at it.
    assert _download(client, BUNDLE, ticket).status_code == 200


def test_minting_needs_the_token(client: TestClient) -> None:
    assert client.post(f"/api/evidence/{BUNDLE}/download-ticket", headers=LOCAL).status_code == 401
    bad = {**LOCAL, "authorization": "Bearer wrong"}
    assert client.post(f"/api/evidence/{BUNDLE}/download-ticket", headers=bad).status_code == 401


def test_minting_for_a_missing_or_unsafe_bundle_fails_like_the_download(
    client: TestClient,
) -> None:
    assert client.post("/api/evidence/nope/download-ticket", headers=BEARER).status_code == 404
    assert client.post("/api/evidence/a.b/download-ticket", headers=BEARER).status_code == 400


def test_a_read_scoped_token_can_mint(client: TestClient) -> None:
    minted = client.post(
        "/api/admin/tokens",
        headers=BEARER,
        json={"label": "reader", "scope": "read", "confirmed": True},
    ).json()
    assert minted["ok"] is True, minted
    headers = {**LOCAL, "authorization": f"Bearer {minted['token']}"}
    r = client.post(f"/api/evidence/{BUNDLE}/download-ticket", headers=headers)
    assert r.status_code == 200, r.text
    assert _download(client, BUNDLE, r.json()["ticket"]).status_code == 200


def test_revoking_the_minting_token_voids_its_ticket(client: TestClient) -> None:
    from novafabric.serve import token_store

    minted = client.post(
        "/api/admin/tokens",
        headers=BEARER,
        json={"label": "reader", "scope": "read", "confirmed": True},
    ).json()
    headers = {**LOCAL, "authorization": f"Bearer {minted['token']}"}
    ticket = client.post(f"/api/evidence/{BUNDLE}/download-ticket", headers=headers).json()[
        "ticket"
    ]
    fp = token_store.fingerprint(minted["token"])
    assert client.delete(f"/api/admin/tokens/{fp}", headers=BEARER).status_code == 200
    r = _download(client, BUNDLE, ticket)
    assert r.status_code == 401
    assert "revoked" in r.json()["detail"]


def test_a_server_token_ticket_needs_no_token_record(app: Any, client: TestClient) -> None:
    """The server token has no record (cannot be revoked): its tickets carry none."""
    ticket = _mint(client)["ticket"]
    assert _download(client, BUNDLE, ticket).status_code == 200


def test_one_caller_minting_in_a_loop_cannot_evict_anothers_ticket(client: TestClient) -> None:
    minted = client.post(
        "/api/admin/tokens",
        headers=BEARER,
        json={"label": "reader", "scope": "read", "confirmed": True},
    ).json()
    other = {**LOCAL, "authorization": f"Bearer {minted['token']}"}
    theirs = client.post(f"/api/evidence/{BUNDLE}/download-ticket", headers=other).json()["ticket"]
    mine = [_mint(client)["ticket"] for _ in range(20)]
    assert _download(client, BUNDLE, theirs).status_code == 200
    assert _download(client, BUNDLE, mine[0]).status_code == 401  # this caller's oldest
    assert _download(client, BUNDLE, mine[-1]).status_code == 200


def test_the_header_token_still_downloads_without_a_ticket(client: TestClient) -> None:
    r = client.get(f"/api/evidence/{BUNDLE}/download", headers=BEARER)
    assert r.status_code == 200
    assert r.headers["cache-control"] == "private, no-store"
    assert "deprecation" not in r.headers


def test_a_wrong_header_token_is_not_rescued_by_a_ticket(client: TestClient) -> None:
    ticket = _mint(client)["ticket"]
    r = client.get(
        f"/api/evidence/{BUNDLE}/download",
        params={"ticket": ticket},
        headers={**LOCAL, "authorization": "Bearer wrong"},
    )
    assert r.status_code == 401


def test_the_mint_route_is_classified_read() -> None:
    assert ROUTE_SCOPES[("POST", "/api/evidence/{bundle_id}/download-ticket")] is Scope.read


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------


def test_store_is_bounded_and_drops_the_oldest() -> None:
    store = dt.DownloadTicketStore(max_tickets=3, clock=lambda: 0.0)
    tickets = [store.mint(f"b{i}", "s") for i in range(5)]
    assert len(store) == 3
    with pytest.raises(dt.TicketInvalidError):
        store.redeem(tickets[0], "b0")
    assert store.redeem(tickets[4], "b4").subject == "s"


def test_store_sweeps_expired_tickets() -> None:
    now = [0.0]
    store = dt.DownloadTicketStore(ttl_s=60, clock=lambda: now[0])
    for i in range(10):
        store.mint(f"b{i}", "s")
    now[0] = 61.0
    store.mint("fresh", "s")
    assert len(store) == 1


def test_store_holds_digests_not_tickets() -> None:
    store = dt.DownloadTicketStore()
    ticket = store.mint("b", "s")
    assert all(ticket not in repr(entry) for entry in store._tickets.values())
    assert ticket.encode() not in store._tickets


def test_store_rejects_bad_configuration() -> None:
    with pytest.raises(ValueError):
        dt.DownloadTicketStore(ttl_s=0)
    with pytest.raises(ValueError):
        dt.DownloadTicketStore(max_tickets=0)


def test_store_returns_the_minting_subject_and_credential() -> None:
    store = dt.DownloadTicketStore()
    redeemed = store.redeem(store.mint("b", "abc123", credential_digest="sha256:x"), "b")
    assert redeemed == dt.RedeemedTicket(subject="abc123", credential_digest="sha256:x")
    assert store.redeem(store.mint("b", "srv"), "b").credential_digest is None


def test_one_subject_minting_in_a_loop_cannot_evict_another_subjects_ticket() -> None:
    store = dt.DownloadTicketStore(clock=lambda: 0.0)
    theirs = store.mint("b", "alice")
    mine = [store.mint("b", "mallory") for _ in range(200)]
    # Far below the global cap of 256: only mallory's own oldest tickets went.
    assert len(store) == 1 + dt.DEFAULT_MAX_PER_SUBJECT
    assert store.held_by("mallory") == dt.DEFAULT_MAX_PER_SUBJECT
    assert store.redeem(theirs, "b").subject == "alice"
    with pytest.raises(dt.TicketInvalidError):
        store.redeem(mine[0], "b")
    assert store.redeem(mine[-1], "b").subject == "mallory"


def test_the_per_subject_cap_drops_that_subjects_oldest_ticket() -> None:
    store = dt.DownloadTicketStore(max_per_subject=2, clock=lambda: 0.0)
    first, second, third = (store.mint("b", "s") for _ in range(3))
    with pytest.raises(dt.TicketInvalidError):
        store.redeem(first, "b")
    assert store.redeem(second, "b").subject == "s"
    assert store.redeem(third, "b").subject == "s"
    assert store.held_by("s") == 0


def test_the_global_cap_is_still_a_backstop() -> None:
    store = dt.DownloadTicketStore(max_tickets=4, max_per_subject=16, clock=lambda: 0.0)
    tickets = [store.mint("b", f"subject-{i}") for i in range(6)]
    assert len(store) == 4
    for gone in tickets[:2]:
        with pytest.raises(dt.TicketInvalidError):
            store.redeem(gone, "b")
    assert store.redeem(tickets[5], "b").subject == "subject-5"


def test_store_rejects_a_zero_per_subject_cap() -> None:
    with pytest.raises(ValueError):
        dt.DownloadTicketStore(max_per_subject=0)


# ---------------------------------------------------------------------------
# ?token= refused on plain HTTP routes (ADR-0228 phase 2)
# ---------------------------------------------------------------------------


def _assert_query_token_refused(r: Any) -> None:
    assert r.status_code == 401
    assert r.json()["detail"] == QUERY_TOKEN_REFUSED
    assert r.headers["www-authenticate"].startswith(INVALID_REQUEST)
    assert "deprecation" not in r.headers  # the phase-1 signal is gone


def test_query_token_alone_is_refused_on_a_plain_route(client: TestClient) -> None:
    _assert_query_token_refused(
        client.get("/api/evidence", params={"token": TOKEN}, headers=LOCAL)
    )


def test_query_token_alone_is_refused_on_a_download(client: TestClient) -> None:
    _assert_query_token_refused(
        client.get(f"/api/evidence/{BUNDLE}/download", params={"token": TOKEN}, headers=LOCAL)
    )


def test_a_percent_encoded_token_key_is_refused_too(app: Any) -> None:
    """``t%6Fken`` decodes to ``token`` in the route; the strip must see it the same way.

    Sent as raw ASGI: an HTTP client would normalise ``%6F`` back to ``o``.
    """
    # The value is escaped too, so the raw bytes hold no literal "token" anywhere.
    query = f"t%6Fken={TOKEN.replace('token', '%74oken')}"
    assert b"token" not in query.encode()
    headers = asyncio.run(_response_start_headers(app, "/api/evidence", query))
    assert headers[":status"] == "401"
    assert headers["www-authenticate"].startswith(INVALID_REQUEST)


def test_other_query_parameters_survive_the_token_strip(client: TestClient) -> None:
    """Only ``token`` is removed: a ticket next to a stray token still redeems."""
    ticket = _mint(client)["ticket"]
    r = client.get(
        f"/api/evidence/{BUNDLE}/download",
        params={"token": "stray", "ticket": ticket},
        headers=LOCAL,
    )
    assert r.status_code == 200, r.text


def test_header_auth_is_not_flagged(client: TestClient) -> None:
    r = client.get("/api/evidence", headers=BEARER)
    assert r.status_code == 200
    assert "deprecation" not in r.headers
    assert "www-authenticate" not in r.headers


def test_a_bearer_header_with_a_stray_query_token_still_succeeds(client: TestClient) -> None:
    r = client.get("/api/evidence", params={"token": "ignored"}, headers=BEARER)
    assert r.status_code == 200
    assert "deprecation" not in r.headers


def test_a_wrong_query_token_gets_the_same_refusal_as_a_right_one(client: TestClient) -> None:
    """The query value is never consulted, so it cannot be an oracle for the token."""
    _assert_query_token_refused(
        client.get("/api/evidence", params={"token": "wrong"}, headers=LOCAL)
    )


def test_a_wrong_bearer_is_not_reported_as_a_query_token_refusal(client: TestClient) -> None:
    wrong = {**LOCAL, "authorization": "Bearer wrong"}
    r = client.get("/api/evidence", params={"token": TOKEN}, headers=wrong)
    assert r.status_code == 401
    assert r.json()["detail"] != QUERY_TOKEN_REFUSED


def test_no_credential_at_all_gets_the_ordinary_401(client: TestClient) -> None:
    r = client.get("/api/evidence", headers=LOCAL)
    assert r.status_code == 401
    assert r.json()["detail"] != QUERY_TOKEN_REFUSED


def test_query_token_use_is_counted(app: Any, client: TestClient) -> None:
    metrics = getattr(app.state, "http_metrics", None)
    if metrics is None:
        pytest.skip("prometheus-client not installed")
    client.get("/api/evidence", params={"token": TOKEN}, headers=LOCAL)
    client.get("/api/evidence", params={"token": TOKEN}, headers=LOCAL)
    client.get("/api/evidence", headers=BEARER)
    client.get("/api/evidence", params={"token": "ignored"}, headers=BEARER)
    text = metrics.render()[0].decode()
    assert 'nova_query_token_requests_total{app="serve",route="/api/evidence"} 2.0' in text


def test_without_metrics_query_token_use_is_logged_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import novafabric.server.observability as obs

    monkeypatch.setattr(obs, "maybe_http_metrics", lambda *_a, **_k: None)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_EVIDENCE_DIR", str(tmp_path / "evidence"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    client = TestClient(create_app(token=TOKEN, capsule_dir=tmp_path, db_path=tmp_path / "r.db"))
    with caplog.at_level(logging.WARNING, logger="novafabric.serve.app"):
        for _ in range(3):
            r = client.get("/api/evidence", params={"token": TOKEN}, headers=LOCAL)
            _assert_query_token_refused(r)
    lines = [rec for rec in caplog.records if "?token=" in rec.getMessage()]
    assert len(lines) == 1
    assert TOKEN not in lines[0].getMessage()


def test_the_first_query_token_use_is_logged_on_a_freshly_booted_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """time.monotonic() counts from boot: 5 s of uptime must still log the first use."""
    import time as real_time
    import types

    import novafabric.serve.app as serve_app
    import novafabric.server.observability as obs

    fake_time = types.SimpleNamespace(
        **{k: getattr(real_time, k) for k in dir(real_time) if not k.startswith("_")}
    )
    fake_time.monotonic = lambda: 5.0
    monkeypatch.setattr(serve_app, "time", fake_time)
    monkeypatch.setattr(obs, "maybe_http_metrics", lambda *_a, **_k: None)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_EVIDENCE_DIR", str(tmp_path / "evidence"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    client = TestClient(create_app(token=TOKEN, capsule_dir=tmp_path, db_path=tmp_path / "r.db"))
    with caplog.at_level(logging.WARNING, logger="novafabric.serve.app"):
        client.get("/api/evidence", params={"token": TOKEN}, headers=LOCAL)
        client.get("/api/evidence", params={"token": TOKEN}, headers=LOCAL)
    lines = [rec for rec in caplog.records if "?token=" in rec.getMessage()]
    assert len(lines) == 1


async def _response_start_headers(app: Any, path: str, query: str) -> dict[str, str]:
    """Headers of the first response message, without consuming an endless SSE body."""
    started = asyncio.Event()
    headers: dict[str, str] = {}

    async def receive() -> dict[str, Any]:
        await asyncio.sleep(3600)
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            headers.update({k.decode(): v.decode() for k, v in message["headers"]})
            headers[":status"] = str(message["status"])
            started.set()

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "root_path": "",
        "query_string": query.encode(),
        "headers": [(b"host", b"127.0.0.1:4321")],
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 4321),
    }
    task = asyncio.create_task(app(scope, receive, send))
    try:
        await asyncio.wait_for(started.wait(), timeout=10)
    finally:
        task.cancel()
        with suppress(BaseException):
            await task
    return headers


def test_the_sse_run_stream_refuses_query_tokens(app: Any) -> None:
    headers = asyncio.run(_response_start_headers(app, "/api/runs/stream", f"token={TOKEN}"))
    assert headers[":status"] == "401"
    assert headers["www-authenticate"].startswith(INVALID_REQUEST)


def test_the_sse_metrics_stream_refuses_query_tokens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    app = create_app(token=TOKEN, capsule_dir=tmp_path, topology_enabled=True)
    headers = asyncio.run(_response_start_headers(app, "/metrics/stream", f"token={TOKEN}"))
    assert headers[":status"] == "401"
    assert headers["www-authenticate"].startswith(INVALID_REQUEST)


def test_the_asgi_helper_sees_the_refusal_on_a_plain_route(app: Any) -> None:
    """The stream tests above rely on this probe seeing the refusal."""
    headers = asyncio.run(_response_start_headers(app, "/api/evidence", f"token={TOKEN}"))
    assert headers[":status"] == "401"
    assert headers["www-authenticate"].startswith(INVALID_REQUEST)


# ---------------------------------------------------------------------------
# A ticket never reaches a log: same redaction as ``?token=``
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            f"GET /api/evidence/b1/download?ticket={'t' * 43} HTTP/1.1",
            "GET /api/evidence/b1/download?ticket=[REDACTED] HTTP/1.1",
        ),
        ("/x?a=1&ticket=abc-DEF_123&b=2", "/x?a=1&ticket=[REDACTED]&b=2"),
        ("/x?TICKET=abc#frag", "/x?TICKET=[REDACTED]#frag"),
        ('"/x?ticket=abc"', '"/x?ticket=[REDACTED]"'),
    ],
)
def test_ticket_values_are_redacted_from_serve_logs(text: str, expected: str) -> None:
    from novafabric.serve.log_redaction import redact_token_query

    assert redact_token_query(text) == expected


@pytest.mark.parametrize(
    "text", ["/x?ticket_id=7", "/x?myticket=7", "ticket=", "a ticket in prose"]
)
def test_other_ticket_like_text_is_kept(text: str) -> None:
    from novafabric.serve.log_redaction import redact_token_query

    assert redact_token_query(text) == text


def test_an_access_log_line_with_a_ticket_is_written_redacted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from novafabric.serve.log_redaction import REDACTED, install_token_redaction

    saved_factory = logging.getLogRecordFactory()
    name = "novafabric.tests.ticket-access-redaction"
    target = logging.getLogger(name)
    lines: list[str] = []

    class _Collect(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            lines.append(self.format(record))

    monkeypatch.setattr(target, "handlers", [_Collect()])
    monkeypatch.setattr(target, "filters", [])
    monkeypatch.setattr(target, "propagate", False)
    target.setLevel(logging.INFO)
    try:
        install_token_redaction([name])
        secret = dt.DownloadTicketStore().mint("b1", "s")
        # uvicorn's access-log call shape.
        target.info(
            '%s - "%s %s HTTP/%s" %d',
            "127.0.0.1:5555",
            "GET",
            f"/api/evidence/b1/download?ticket={secret}",
            "1.1",
            200,
        )
    finally:
        logging.setLogRecordFactory(saved_factory)
    assert lines == [
        f'127.0.0.1:5555 - "GET /api/evidence/b1/download?ticket={REDACTED} HTTP/1.1" 200'
    ]
    assert secret not in lines[0]


def test_support_bundle_and_audit_redaction_drop_ticket_values() -> None:
    from novafabric.support_bundle._redact import (
        REDACTED,
        REDACTION_RULESET_VERSION,
        redact_line,
        redact_value,
    )

    assert REDACTION_RULESET_VERSION == "v24"
    secret = dt.DownloadTicketStore().mint("b1", "s")
    line = f"GET http://127.0.0.1:4321/api/evidence/b1/download?ticket={secret}&x=1"
    assert redact_line(line) == (
        f"GET http://127.0.0.1:4321/api/evidence/b1/download?ticket={REDACTED}&x=1"
    )
    assert secret not in str(redact_value({"url": f"/api/evidence/b1/download?ticket={secret}"}))


def test_a_token_that_ends_between_the_check_and_the_lookup_gets_no_ticket(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Treating "no longer found" as the server token gave a ticket nothing could revoke."""
    import sys

    from novafabric.serve import token_store

    token_store.issue("ends", "ends-between-check-and-lookup-0123456789", "read", ttl_s=600)
    real = token_store.find_active

    def ends_after_the_auth_check(candidate: str) -> Any:
        # The auth check sees the token; the later digest lookup finds it gone.
        if sys._getframe(1).f_code.co_name == "_issued_credential_digest":
            return None
        return real(candidate)

    monkeypatch.setattr(token_store, "find_active", ends_after_the_auth_check)
    headers = {**LOCAL, "authorization": "Bearer ends-between-check-and-lookup-0123456789"}
    r = client.post(f"/api/evidence/{BUNDLE}/download-ticket", headers=headers)

    assert r.status_code == 401, r.text
    assert "ticket" not in r.json()
