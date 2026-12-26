"""Dashboard sign-in is written to the audit log, and refused sign-ins are rate limited.

``POST /api/session`` records ``session.sign_in``, ``DELETE /api/session`` records
``session.sign_out`` and a refusal records ``session.refused``. No record holds what was
presented. After too many refusals from one address the answer is 429 with
``Retry-After``; a fresh link and the sessions already open still work.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware  # noqa: E402

from novafabric.serve import token_store  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.serve.auth import token_fingerprint  # noqa: E402
from novafabric.serve.browser_session import BrowserSessions  # noqa: E402
from novafabric.serve.sign_in_limit import (  # noqa: E402
    MAX_FOREIGN_REFUSAL_RECORDS,
    MAX_REFUSAL_RECORDS,
    REFUSAL_LIMIT,
    REFUSAL_WINDOW_S,
    RefusalWindow,
    source_of,
)

TOKEN = "session-server-token-0123456789"
WRONG = "guessed-password-never-to-be-logged"
BASE = "http://127.0.0.1:4321"
OPENING = {"x-nova-session": "new", "sec-fetch-site": "same-origin"}


class Built:
    def __init__(self, app: Any, sessions: BrowserSessions, log: Path) -> None:
        self.app = app
        self.sessions = sessions
        self.log = log
        self.now = 1000.0
        sessions.clock = lambda: self.now

    def client(self, host: str = "127.0.0.1") -> TestClient:
        return TestClient(self.app, base_url=BASE, client=(host, 50000))

    def link(self, client: TestClient, ticket: str | None = None) -> Any:
        ticket = ticket or self.sessions.mint_link_ticket()
        return client.post("/api/session", json={"ticket": ticket}, headers=OPENING)

    def bearer(self, client: TestClient, token: str, **more: str) -> Any:
        headers = {**OPENING, "authorization": f"Bearer {token}", **more}
        return client.post("/api/session", json={}, headers=headers)

    def records(self, action: str | None = None) -> list[dict[str, Any]]:
        if not self.log.exists():
            return []
        records = [json.loads(line) for line in self.log.read_text().splitlines()]
        return [r for r in records if action is None or r["action"] == action]

    def use_up_the_limit(self, client: TestClient) -> None:
        for _ in range(REFUSAL_LIMIT):
            assert self.bearer(client, WRONG).status_code == 401


def page_headers(res: Any) -> dict[str, str]:
    return {"x-nova-session": res.json()["page_key"], "sec-fetch-site": "same-origin"}


@pytest.fixture()
def built(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Built]:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit-log.jsonl"))
    (tmp_path / "capsules").mkdir()
    sessions = BrowserSessions(TOKEN, link_dir=tmp_path / "links")
    app = create_app(
        token=TOKEN,
        capsule_dir=tmp_path / "capsules",
        db_path=tmp_path / "r.db",
        browser_sessions=sessions,
    )
    yield Built(app, sessions, tmp_path / "audit.jsonl")


# ---------- what is recorded ----------


def test_a_link_sign_in_is_recorded_without_any_secret(built: Built) -> None:
    ticket = built.sessions.mint_link_ticket()
    res = built.link(built.client(), ticket)
    assert res.status_code == 200, res.text

    (record,) = built.records("session.sign_in")
    assert record["result"] == "ok"
    assert record["args"] == {"method": "link"}
    assert record["actor_token_fp"] == token_fingerprint(TOKEN)
    written = built.log.read_text()
    for secret in (TOKEN, ticket, res.json()["page_key"], *res.cookies.values()):
        assert secret not in written
    assert "127.0.0.1" not in written  # no other record holds a source address


def test_a_token_sign_in_is_recorded_under_that_tokens_fingerprint(built: Built) -> None:
    issued = "issued-viewer-token-abcdefghij"
    record = token_store.issue("viewer", issued, "read")
    assert built.bearer(built.client(), issued).status_code == 200

    (written,) = built.records("session.sign_in")
    assert written["args"] == {"method": "token"}
    assert written["actor_token_fp"] == record["fingerprint"]
    assert issued not in built.log.read_text()


def test_a_sign_out_is_recorded_once(built: Built) -> None:
    client = built.client()
    page = page_headers(built.link(client))
    assert client.delete("/api/session", headers=page).status_code == 200
    assert client.delete("/api/session", headers=page).status_code == 200

    (record,) = built.records("session.sign_out")
    assert record["actor_token_fp"] == token_fingerprint(TOKEN)
    assert page["x-nova-session"] not in built.log.read_text()


def test_signing_in_with_another_token_records_the_sign_out_of_the_old(built: Built) -> None:
    issued = "issued-viewer-token-abcdefghij"
    record = token_store.issue("viewer", issued, "read")
    client = built.client()
    page = page_headers(built.bearer(client, issued))
    assert built.bearer(client, TOKEN, **{"x-nova-session": page["x-nova-session"]}).is_success

    assert [r["actor_token_fp"] for r in built.records("session.sign_out")] == [
        record["fingerprint"]
    ]


def test_signing_in_again_with_the_same_token_records_no_sign_out(built: Built) -> None:
    client = built.client()
    page = page_headers(built.bearer(client, TOKEN))
    assert built.bearer(client, TOKEN, **{"x-nova-session": page["x-nova-session"]}).is_success
    assert built.records("session.sign_out") == []


def test_a_sign_in_and_out_say_when_their_record_was_lost(built: Built) -> None:
    built.log.mkdir()  # nothing can be appended to a directory
    client = built.client()
    opened = built.bearer(client, TOKEN)
    assert opened.status_code == 200, opened.text
    assert opened.json()["audit_recorded"] is False
    closed = client.delete("/api/session", headers=page_headers(opened))
    assert closed.status_code == 200, closed.text
    assert closed.json() == {"ok": True, "audit_recorded": False}


def test_a_recorded_sign_in_answer_has_no_audit_field(built: Built) -> None:
    assert set(built.bearer(built.client(), TOKEN).json()) == {"expires_in", "page_key"}


@pytest.mark.parametrize("method", ["link", "token"])
def test_a_refused_sign_in_is_recorded_without_what_was_presented(
    built: Built, method: str
) -> None:
    client = built.client()
    res = built.link(client, WRONG) if method == "link" else built.bearer(client, WRONG)
    assert res.status_code == 401

    (record,) = built.records("session.refused")
    assert record["result"] == "denied"
    assert record["args"] == {"method": method}
    assert record["actor_token_fp"] == "anonymous"
    assert record["error"]
    assert WRONG not in built.log.read_text()
    assert built.records("session.sign_in") == []


def test_a_cross_site_sign_in_is_recorded_but_does_not_use_up_the_limit(built: Built) -> None:
    client = built.client()
    foreign = {**OPENING, "sec-fetch-site": "cross-site"}
    for _ in range(REFUSAL_LIMIT * 3):
        res = client.post("/api/session", json={"ticket": WRONG}, headers=foreign)
        assert res.status_code == 403

    # Recorded, but not one line for each request.
    assert len(built.records("session.refused")) == REFUSAL_LIMIT
    assert built.bearer(client, TOKEN).status_code == 200


# ---------- the limit ----------


def test_too_many_refusals_answer_429_with_retry_after(built: Built) -> None:
    client = built.client()
    built.use_up_the_limit(client)

    for token in (WRONG, TOKEN):  # a right guess is not told apart from a wrong one
        res = built.bearer(client, token)
        assert res.status_code == 429, res.text
        assert res.headers["retry-after"] == str(int(REFUSAL_WINDOW_S))
        assert "set-cookie" not in res.headers
    assert built.records("session.sign_in") == []


def test_the_limit_ends_and_retry_after_counts_down(built: Built) -> None:
    client = built.client()
    built.use_up_the_limit(client)

    built.now += REFUSAL_WINDOW_S - 1
    assert built.bearer(client, TOKEN).headers["retry-after"] == "1"
    built.now += 1
    assert built.bearer(client, TOKEN).status_code == 200


def test_a_fresh_link_still_signs_in_from_a_limited_address(built: Built) -> None:
    client = built.client()
    built.use_up_the_limit(client)

    assert built.link(client).status_code == 200
    assert built.link(client, WRONG).status_code == 429


def test_another_address_is_not_limited(built: Built) -> None:
    built.use_up_the_limit(built.client("10.0.0.1"))
    assert built.bearer(built.client("10.0.0.2"), TOKEN).status_code == 200


def test_loopback_addresses_share_one_limit_and_a_link_still_signs_in(built: Built) -> None:
    for n in range(REFUSAL_LIMIT):
        assert built.bearer(built.client(f"127.0.{n}.1"), WRONG).status_code == 401

    for host in ("127.9.9.9", "::1", "::ffff:127.0.0.7"):
        assert built.bearer(built.client(host), TOKEN).status_code == 429, host
    assert built.link(built.client("127.9.9.9")).status_code == 200
    assert built.bearer(built.client("10.0.0.2"), TOKEN).status_code == 200


def test_an_open_session_keeps_working_and_can_sign_out(built: Built) -> None:
    client = built.client()
    page = page_headers(built.link(client))
    built.use_up_the_limit(client)

    assert client.get("/api/runs", headers=page).status_code == 200
    assert client.delete("/api/session", headers=page).status_code == 200


def test_successful_sign_ins_are_not_limited(built: Built) -> None:
    client = built.client()
    for _ in range(REFUSAL_LIMIT * 2):
        assert built.bearer(client, TOKEN).status_code == 200


def test_forwarded_for_is_ignored_without_a_trusted_proxy(built: Built) -> None:
    client = built.client()
    for n in range(REFUSAL_LIMIT):
        assert built.bearer(client, WRONG, **{"x-forwarded-for": f"10.1.0.{n}"}).is_client_error
    assert built.bearer(client, TOKEN, **{"x-forwarded-for": "10.2.0.1"}).status_code == 429


def test_a_trusted_proxy_keeps_the_addresses_behind_it_apart(built: Built) -> None:
    proxied = ProxyHeadersMiddleware(built.app, trusted_hosts="127.0.0.1")
    client = TestClient(proxied, base_url=BASE, client=("127.0.0.1", 50000))
    for _ in range(REFUSAL_LIMIT):
        assert built.bearer(client, WRONG, **{"x-forwarded-for": "10.1.0.1"}).status_code == 401

    assert built.bearer(client, TOKEN, **{"x-forwarded-for": "10.1.0.1"}).status_code == 429
    assert built.bearer(client, TOKEN, **{"x-forwarded-for": "10.1.0.2"}).status_code == 200


# ---------- what the log and the memory are bounded by ----------


def test_refusals_over_the_limit_are_recorded_once_a_window(built: Built) -> None:
    client = built.client()
    built.use_up_the_limit(client)
    for _ in range(30):
        assert built.bearer(client, WRONG).status_code == 429

    records = built.records("session.refused")
    assert len(records) == REFUSAL_LIMIT + 1
    assert records[-1]["error"] == "too many refused sign-ins from this address"


def test_many_addresses_cannot_grow_the_audit_log_without_bound(built: Built) -> None:
    for n in range(MAX_REFUSAL_RECORDS + 20):
        assert built.bearer(built.client(f"10.3.{n // 250}.{n % 250}"), WRONG).status_code == 401
    assert len(built.records("session.refused")) == MAX_REFUSAL_RECORDS

    built.now += REFUSAL_WINDOW_S
    assert built.bearer(built.client(), WRONG).status_code == 401
    assert len(built.records("session.refused")) == MAX_REFUSAL_RECORDS + 1


def test_requests_of_another_origin_cannot_keep_a_wrong_token_out_of_the_log(
    built: Built, caplog: pytest.LogCaptureFixture
) -> None:
    foreign = {**OPENING, "sec-fetch-site": "cross-site"}
    for n in range(MAX_REFUSAL_RECORDS + 20):
        client = built.client(f"10.4.{n // 250}.{n % 250}")
        assert client.post("/api/session", json={}, headers=foreign).status_code == 403
    assert len(built.records("session.refused")) == MAX_FOREIGN_REFUSAL_RECORDS
    assert caplog.text.count("sign-in requests of another origin") == 1

    assert built.bearer(built.client("10.5.0.1"), WRONG).status_code == 401
    assert len(built.records("session.refused")) == MAX_FOREIGN_REFUSAL_RECORDS + 1


def test_the_window_holds_a_bounded_number_of_addresses() -> None:
    window = RefusalWindow(2, 60.0, max_keys=3, clock=lambda: 0.0)
    for key in ("a", "b", "c", "d"):
        assert window.take(key)
        assert window.take(key)
        assert not window.take(key)
    assert len(window) == 3
    assert window.retry_after("a") == 0  # the longest unused was forgotten
    assert window.retry_after("d") == 60


@pytest.mark.parametrize(
    ("host", "source"),
    [
        ("10.0.0.1", "10.0.0.1"),
        ("::ffff:10.0.0.1", "10.0.0.1"),
        ("2001:db8:1:2:3:4:5:6", "2001:db8:1:2::/64"),
        ("2001:db8:1:2::9", "2001:db8:1:2::/64"),
        ("127.0.0.1", "loopback"),
        ("127.200.3.9", "loopback"),
        ("::1", "loopback"),
        ("::ffff:127.0.0.2", "loopback"),
        ("x" * 500, "x" * 64),
        (None, "unknown"),
    ],
)
def test_one_ipv6_network_is_one_source(host: str | None, source: str) -> None:
    assert source_of(host) == source


# ---------- an audit log that cannot be written ----------


def test_sign_in_and_sign_out_go_on_when_the_log_cannot_be_written(built: Built) -> None:
    built.log.mkdir()  # nothing can be appended to a directory
    client = built.client()
    res = built.link(client)
    assert res.status_code == 200, res.text
    assert client.delete("/api/session", headers=page_headers(res)).status_code == 200
    assert built.bearer(client, WRONG).status_code == 401
