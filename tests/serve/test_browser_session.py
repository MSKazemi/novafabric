"""The dashboard link carries a single-use ticket, exchanged for a session cookie.

``POST /api/session`` swaps the ticket in the printed link (or a Bearer token) for
an HttpOnly, SameSite=Strict cookie and a page key. Cookies are not separated by
port, so the cookie counts only on a same-origin request whose ``X-Nova-Session``
is that key; a Bearer header behaves as before.
"""

from __future__ import annotations

import os
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware  # noqa: E402

from novafabric.serve import link_files, token_store  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.serve.browser_session import (  # noqa: E402
    LINK_TICKET_TTL_S,
    SESSION_TTL_S,
    BrowserSessions,
)

TOKEN = "session-server-token-0123456789"
VIEWER = "session-viewer-token-abcdefghij"
BASE = "http://127.0.0.1:4321"
COOKIE = "nova_session_4321"
#: What the page sends to open a session, before it has a page key.
OPENING = {"x-nova-session": "new", "sec-fetch-site": "same-origin"}


def page_headers(res: Any) -> dict[str, str]:
    """What the page sends afterwards: the key the exchange answered with."""
    return {"x-nova-session": res.json()["page_key"], "sec-fetch-site": "same-origin"}


class Built:
    def __init__(self, app: Any, sessions: BrowserSessions) -> None:
        self.app = app
        self.sessions = sessions
        self.now = 1000.0
        sessions.clock = lambda: self.now

    def client(self, base: str = BASE) -> TestClient:
        return TestClient(self.app, base_url=base)

    def signed_in(self) -> tuple[TestClient, dict[str, str]]:
        client = self.client()
        res = self.exchange(client)
        assert res.status_code == 200, res.text
        return client, page_headers(res)

    def exchange(self, client: TestClient, held: dict[str, str] | None = None) -> Any:
        """*held* is what the page already stores for a session it has."""
        return client.post(
            "/api/session",
            json={"ticket": self.sessions.mint_link_ticket()},
            headers=held or OPENING,
        )


@pytest.fixture()
def built(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Built]:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit-log.jsonl"))
    (tmp_path / "capsules").mkdir()
    for page in ("dashboard", "topology"):
        (tmp_path / "static" / page).mkdir(parents=True)
        (tmp_path / "static" / page / "index.html").write_text(f"<p>{page} page</p>")
    sessions = BrowserSessions(TOKEN, link_dir=tmp_path / "links")
    app = create_app(
        token=TOKEN,
        capsule_dir=tmp_path / "capsules",
        db_path=tmp_path / "r.db",
        static_dir=tmp_path / "static",
        browser_sessions=sessions,
    )
    yield Built(app, sessions)


def _issue(client: TestClient, headers: dict[str, str]) -> int:
    return client.post(
        "/api/admin/tokens", json={"label": "made-by-test", "confirmed": True}, headers=headers
    ).status_code


# ---------- the exchange ----------


def test_the_link_ticket_is_exchanged_for_a_strict_httponly_cookie(built: Built) -> None:
    client = built.client()
    res = built.exchange(client)
    assert res.status_code == 200, res.text
    body = res.json()
    assert set(body) == {"expires_in", "page_key"}
    assert body["expires_in"] == int(SESSION_TTL_S)
    assert len(body["page_key"]) >= 32
    cookie = res.headers["set-cookie"]
    assert cookie.startswith(f"{COOKIE}=")
    attributes = {part.strip().lower() for part in cookie.split(";")[1:]}
    assert {"httponly", "samesite=strict", "path=/"} <= attributes
    assert "secure" not in attributes, "a Secure cookie is dropped over plain http"
    assert body["page_key"] not in cookie, "the cookie alone must not be enough"
    assert res.headers["cache-control"] == "private, no-store"
    assert TOKEN not in cookie + res.text
    assert client.get("/api/stats", headers=page_headers(res)).status_code == 200


def test_the_cookie_is_secure_over_tls(built: Built) -> None:
    res = built.exchange(built.client("https://127.0.0.1:4321"))
    assert res.status_code == 200, res.text
    assert "; secure" in res.headers["set-cookie"].lower()


@pytest.mark.parametrize(("trusted", "secure"), [("*", True), ("10.0.0.1", False)])
def test_forwarded_proto_counts_only_from_a_trusted_proxy(
    built: Built, trusted: str, secure: bool
) -> None:
    """As for the rest of the server: uvicorn applies it for trusted peers only."""
    client = TestClient(ProxyHeadersMiddleware(built.app, trusted_hosts=trusted), base_url=BASE)
    res = client.post(
        "/api/session",
        json={"ticket": built.sessions.mint_link_ticket()},
        headers={**OPENING, "x-forwarded-proto": "https"},
    )
    assert res.status_code == 200, res.text
    assert ("; secure" in res.headers["set-cookie"].lower()) is secure


def test_a_link_ticket_works_once(built: Built) -> None:
    ticket = built.sessions.mint_link_ticket()
    assert built.client().post("/api/session", json={"ticket": ticket}, headers=OPENING).is_success
    again = built.client().post("/api/session", json={"ticket": ticket}, headers=OPENING)
    assert again.status_code == 401
    assert "set-cookie" not in again.headers


def test_an_expired_link_ticket_is_refused(built: Built) -> None:
    ticket = built.sessions.mint_link_ticket()
    built.now += LINK_TICKET_TTL_S + 1
    res = built.client().post("/api/session", json={"ticket": ticket}, headers=OPENING)
    assert res.status_code == 401
    assert "set-cookie" not in res.headers


# ---------- links made by `nova serve --new-link` ----------


def _open_with(built: Built, ticket: str) -> int:
    res = built.client().post("/api/session", json={"ticket": ticket}, headers=OPENING)
    return int(res.status_code)


def test_a_link_file_signs_in_once(built: Built, tmp_path: Path) -> None:
    ticket = link_files.create_link(tmp_path / "links")
    (entry,) = (tmp_path / "links").iterdir()
    assert ticket not in entry.name and entry.read_bytes() == b""
    assert entry.stat().st_mode & 0o777 == 0o600
    assert (tmp_path / "links").stat().st_mode & 0o777 == 0o700
    assert _open_with(built, ticket) == 200
    assert _open_with(built, ticket) == 401
    assert list((tmp_path / "links").iterdir()) == []


def test_an_expired_link_file_is_refused_and_swept(built: Built, tmp_path: Path) -> None:
    directory = tmp_path / "links"
    ticket = link_files.create_link(directory)
    stale = link_files.create_link(directory)
    old = time.time() - LINK_TICKET_TTL_S - 1
    for entry in directory.iterdir():
        os.utime(entry, (old, old))
    assert _open_with(built, ticket) == 401
    link_files.create_link(directory)
    assert len(list(directory.iterdir())) == 1, "the other stale one is gone"
    assert _open_with(built, stale) == 401


def test_a_link_file_of_another_user_is_refused(
    built: Built, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ticket = link_files.create_link(tmp_path / "links")
    mine = os.geteuid()
    monkeypatch.setattr(os, "geteuid", lambda: mine + 1)
    assert _open_with(built, ticket) == 401


@pytest.mark.parametrize("mode", [0o720, 0o702, 0o777], ids=["group", "other", "both"])
def test_a_link_in_a_directory_others_can_write_is_refused(
    built: Built, tmp_path: Path, mode: int
) -> None:
    directory = tmp_path / "links"
    ticket = link_files.create_link(directory)
    directory.chmod(mode)
    assert _open_with(built, ticket) == 401
    directory.chmod(0o700)
    assert _open_with(built, ticket) == 200, "nothing was used up by the refusal"


def test_a_link_in_a_directory_of_another_user_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = tmp_path / "links"
    ticket = link_files.create_link(directory)
    real = os.stat

    def stat_of_another_users_directory(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        info = real(path, *args, **kwargs)
        if os.fspath(path) != str(directory):
            return info
        fields = list(info)
        fields[4] = info.st_uid + 1  # st_uid; the file inside stays ours
        return os.stat_result(fields)

    with monkeypatch.context() as patched:
        patched.setattr(os, "stat", stat_of_another_users_directory)
        assert link_files.take_link(directory, ticket) is False
    assert link_files.take_link(directory, ticket) is True


def test_an_odd_ticket_is_just_refused(built: Built, tmp_path: Path) -> None:
    link_files.create_link(tmp_path / "links")
    assert _open_with(built, "../../etc/passwd") == 401
    assert link_files.take_link(tmp_path / "links", "\ud800") is False


# ---------- the cookie alone is not enough ----------


@pytest.mark.parametrize(
    "key", [None, "", "1", "new", "A" * 43, TOKEN],
    ids=["absent", "empty", "one", "opening-value", "wrong-key", "the-token"],
)
def test_a_replayed_cookie_without_the_page_key_is_refused(
    built: Built, key: str | None
) -> None:
    """Another service on this host receives the cookie: cookies ignore the port."""
    client, page = built.signed_in()
    replay = built.client()
    replay.cookies.set(COOKIE, client.cookies[COOKIE])
    headers = {} if key is None else {"x-nova-session": key}
    assert replay.get("/api/stats", headers=headers).status_code == 401
    assert _issue(replay, headers) == 401
    assert replay.delete("/api/session", headers=headers).status_code == 403
    assert client.get("/api/stats", headers=page).status_code == 200, "still signed in"


def test_the_key_of_another_session_is_refused(built: Built) -> None:
    client, _ = built.signed_in()
    _, other = built.signed_in()
    assert client.get("/api/stats", headers=other).status_code == 401


def test_signing_in_again_keeps_the_page_key_of_other_tabs(built: Built) -> None:
    client, page = built.signed_in()
    first_cookie = client.cookies[COOKIE]
    again = built.exchange(client, page)
    assert page_headers(again) == page
    assert client.cookies[COOKIE] != first_cookie
    assert client.get("/api/stats", headers=page).status_code == 200
    stale = built.client()
    stale.cookies.set(COOKIE, first_cookie)
    assert stale.get("/api/stats", headers=page).status_code == 401


def test_another_credential_does_not_learn_the_page_key(built: Built) -> None:
    """A stolen cookie plus a weaker token must not yield the stolen session's key."""
    token_store.issue("viewer", VIEWER, "read")
    client, page = built.signed_in()
    res = client.post(
        "/api/session", json={}, headers={**OPENING, "authorization": f"Bearer {VIEWER}"}
    )
    assert res.status_code == 200, res.text
    assert page_headers(res) != page


# ---------- cross-site requests ----------


def test_a_same_origin_post_with_the_cookie_is_accepted(built: Built) -> None:
    client, page = built.signed_in()
    assert _issue(client, page) == 200


@pytest.mark.parametrize(
    "headers",
    [
        {"sec-fetch-site": "cross-site"},
        {"sec-fetch-site": "same-site"},
        {"origin": "http://evil.example"},
        {"origin": "http://127.0.0.1:9999"},
        {"origin": "null"},
        {"origin": "http://["},
    ],
    ids=["cross-site", "same-site", "other-host", "other-port", "opaque", "malformed"],
)
def test_a_cross_site_post_is_refused_even_with_the_page_key(
    built: Built, headers: dict[str, str]
) -> None:
    client, page = built.signed_in()
    assert _issue(client, {"x-nova-session": page["x-nova-session"], **headers}) == 401
    listed = client.get("/api/admin/tokens", headers=page).json()["tokens"]
    assert listed == [], "the refused request must not have done anything"


def test_a_matching_origin_is_enough_without_fetch_metadata(built: Built) -> None:
    """Plain http on another host than loopback: browsers send Origin only."""
    client, page = built.signed_in()
    headers = {"x-nova-session": page["x-nova-session"], "origin": BASE}
    assert _issue(client, headers) == 200


# ---------- Bearer clients are unchanged ----------


def test_a_bearer_request_needs_neither_cookie_nor_page_headers(built: Built) -> None:
    headers = {"authorization": f"Bearer {TOKEN}", "origin": "http://evil.example"}
    assert _issue(built.client(), headers) == 200


def test_a_bad_bearer_is_not_rescued_by_the_cookie(built: Built) -> None:
    client, page = built.signed_in()
    res = client.get("/api/stats", headers={**page, "authorization": "Bearer wrong"})
    assert res.status_code == 401


# ---------- the life of a session ----------


def test_a_second_tab_shares_the_cookie_and_the_page_key(built: Built) -> None:
    first, page = built.signed_in()
    second = built.client()
    second.cookies = first.cookies
    assert second.get("/api/stats", headers=page).status_code == 200


def test_a_session_expires_and_cannot_renew_itself(built: Built) -> None:
    client, page = built.signed_in()
    assert client.post("/api/session", json={}, headers=page).status_code == 401
    built.now += SESSION_TTL_S + 1
    assert client.get("/api/stats", headers=page).status_code == 401


def test_logout_ends_the_session_and_clears_the_cookie(built: Built) -> None:
    client, page = built.signed_in()
    kept = client.cookies[COOKIE]
    refused = client.delete("/api/session", headers={**page, "sec-fetch-site": "cross-site"})
    assert refused.status_code == 403
    assert client.get("/api/stats", headers=page).status_code == 200

    res = client.delete("/api/session", headers=page)
    assert res.status_code == 200, res.text
    assert "max-age=0" in res.headers["set-cookie"].lower()
    stale = built.client()
    stale.cookies.set(COOKIE, kept)
    assert stale.get("/api/stats", headers=page).status_code == 401


def test_a_bearer_exchange_keeps_the_scope_and_ends_with_revocation(built: Built) -> None:
    record = token_store.issue("viewer", VIEWER, "read")
    client = built.client()
    res = client.post(
        "/api/session", json={}, headers={**OPENING, "authorization": f"Bearer {VIEWER}"}
    )
    assert res.status_code == 200, res.text
    page = page_headers(res)
    assert client.get("/api/stats", headers=page).status_code == 200
    assert _issue(client, page) == 403

    assert token_store.revoke(str(record["fingerprint"]))
    assert client.get("/api/stats", headers=page).status_code == 401


def test_an_unknown_bearer_opens_no_session(built: Built) -> None:
    res = built.client().post(
        "/api/session", json={}, headers={**OPENING, "authorization": "Bearer nope"}
    )
    assert res.status_code == 401
    assert "set-cookie" not in res.headers


def test_the_number_of_sessions_is_bounded() -> None:
    sessions = BrowserSessions(TOKEN, max_sessions=3)
    opened = [sessions.open(TOKEN) for _ in range(4)]
    assert sessions.token_for(*opened[0]) is None
    assert [sessions.token_for(*pair) for pair in opened[1:]] == [TOKEN] * 3


# ---------- a token in a URL signs in nowhere ----------


def test_the_server_token_in_the_query_of_an_api_route_is_401(built: Built) -> None:
    assert built.client().get(f"/api/stats?token={TOKEN}").status_code == 401


@pytest.mark.parametrize("page", ["/dashboard", "/dashboard/", "/topology/"])
def test_a_page_link_with_the_token_does_not_sign_in(built: Built, page: str) -> None:
    client = built.client()
    res = client.get(f"{page}?token={TOKEN}")
    assert res.status_code == 200 and "page</p>" in res.text, "the page itself is served"
    assert "set-cookie" not in res.headers
    assert not client.cookies
    assert client.get("/api/stats").status_code == 401


def test_the_cookie_ends_with_the_browser_session(built: Built) -> None:
    cookie = built.exchange(built.client()).headers["set-cookie"].lower()
    assert "max-age" not in cookie and "expires=" not in cookie


def test_a_replayed_cookie_cannot_end_the_session_by_signing_in(built: Built) -> None:
    client, page = built.signed_in()
    attacker = built.client()
    attacker.cookies.set(COOKIE, client.cookies[COOKIE])
    opened = built.exchange(attacker)
    assert opened.status_code == 200
    assert page_headers(opened) != page
    assert client.get("/api/stats", headers=page).status_code == 200


# ---------- streams ----------


def test_the_cookie_mints_a_stream_ticket_but_does_not_open_a_stream(built: Built) -> None:
    client, page = built.signed_in()
    res = client.post("/api/stream-ticket", json={"stream": "runs"}, headers=page)
    assert res.status_code == 200, res.text
    # EventSource sends the cookie and cannot send the header: a ticket is still needed.
    assert client.get("/api/runs/stream").status_code == 401


def test_the_public_sign_in_body_is_bounded(built: Built) -> None:
    """``POST /api/session`` is read before anyone is signed in, so it is held small."""
    res = built.client().post(
        "/api/session", content=b'{"ticket": "' + b"x" * 8192 + b'"}',
        headers={**OPENING, "content-type": "application/json"},
    )

    assert res.status_code == 413
