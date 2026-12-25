"""Signing out ends what the browser session left open, not only its next request.

A live stream outlives the request that opened it, and a viewer token
(``POST /api/topology/credential``) outlives the page that asked for it. Sign-out
(``DELETE /api/session``) and ``nova serve --end-sessions`` end both. The session's time
limits do not: an open stream is not a request, so they would cut a page left on screen.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve import link_files, token_store  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.serve.browser_session import (  # noqa: E402
    MAX_SESSIONS_PER_SUBJECT,
    SESSION_IDLE_TTL_S,
    SESSION_TTL_S,
    BrowserSessions,
)
from serve.test_stream_auth import (  # noqa: E402
    BEARER,
    HOST,
    SSE_STREAMS,
    STREAM_NAMES,
    TOKEN,
    WAIT_S,
    Stream,
)

READ_TOKEN = "nvfa_" + "r" * 43
SOCKETS = {"topology": "/topology/stream", "tv5": "/api/tv5/ws"}


class Page:
    """One signed-in dashboard page: its cookie and its page key."""

    def __init__(self, app: Any, sessions: BrowserSessions) -> None:
        self.client = TestClient(app, base_url=f"http://{HOST}")
        self._sessions = sessions
        self.headers = {"x-nova-session": "new", "sec-fetch-site": "same-origin"}
        self.sign_in()

    def sign_in(self, token: str | None = None) -> None:
        """With a new link, or with a pasted *token*."""
        body = {} if token else {"ticket": self._sessions.mint_link_ticket()}
        headers = self.headers | ({"authorization": f"Bearer {token}"} if token else {})
        res = self.client.post("/api/session", json=body, headers=headers)
        assert res.status_code == 200, res.text
        self.headers["x-nova-session"] = res.json()["page_key"]

    def ticket(self, stream: str) -> str:
        res = self.client.post("/api/stream-ticket", json={"stream": stream}, headers=self.headers)
        assert res.status_code == 200, res.text
        return f"ticket={res.json()['ticket']}"

    def stream(self) -> Any:
        """The credential of a stream this page has open."""
        auth = self.client.app.state.stream_auth
        return auth.redeem_ticket(self.ticket("runs").removeprefix("ticket="), "/api/runs/stream")

    def viewer_token(self) -> str:
        res = self.client.post("/api/topology/credential", headers=self.headers)
        assert res.status_code == 200, res.text
        return str(res.json()["token"])

    def raw_headers(self) -> dict[str, str]:
        cookie = "; ".join(f"{k}={v}" for k, v in self.client.cookies.items())
        return {"host": HOST, "cookie": cookie, **self.headers}

    def sign_out(self) -> int:
        return self.client.delete("/api/session", headers=self.headers).status_code


class Built:
    def __init__(self, app: Any, sessions: BrowserSessions, links: Path) -> None:
        self.app, self.sessions, self.links = app, sessions, links
        self.now = 1000.0
        sessions.clock = lambda: self.now

    def page(self) -> Page:
        return Page(self.app, self.sessions)


@pytest.fixture()
def build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., Built]:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(tmp_path / "audit.jsonl"))
    (tmp_path / "capsules").mkdir()

    def _build(recheck: str = "0.05") -> Built:
        from novafabric.cli.serve import _build_tv5_router

        monkeypatch.setenv("NOVA_SERVE_STREAM_RECHECK_SECONDS", recheck)
        links = tmp_path / "links"
        sessions = BrowserSessions(TOKEN, link_dir=links)
        app = create_app(
            token=TOKEN,
            capsule_dir=tmp_path / "capsules",
            db_path=None,
            topology_enabled=True,
            extra_routers=[_build_tv5_router(TOKEN)[0]],
            browser_sessions=sessions,
        )
        return Built(app, sessions, links)

    return _build


async def _opened(*streams: Stream) -> None:
    for stream in streams:
        assert await stream.started() == 200


# ---------- open streams ----------


@pytest.mark.parametrize("path", SSE_STREAMS)
def test_sign_out_ends_the_open_streams_of_that_session_at_once(build: Any, path: str) -> None:
    built = build("30")  # no interval is waited for
    mine, theirs = built.page(), built.page()
    by_ticket, other = (p.ticket(STREAM_NAMES[path]) for p in (mine, theirs))

    async def scenario() -> None:
        ends = [
            Stream(built.app, path, query=by_ticket),
            Stream(built.app, path, headers=mine.raw_headers()),  # the cookie, no ticket
        ]
        stays = [
            Stream(built.app, path, query=other),
            Stream(built.app, path, headers=BEARER),  # no session is behind it
        ]
        try:
            await _opened(*ends, *stays)
            assert not await ends[0].ends_within(0.2), "the stream ended while signed in"
            out = Stream(
                built.app, "/api/session", method="DELETE", headers=mine.raw_headers()
            )
            assert await out.started() == 200
            for stream in ends:
                assert await stream.ends_within(WAIT_S), "still open after sign-out"
            for stream in stays:
                assert not await stream.ends_within(0.2), "sign-out ended another's stream"
        finally:
            for stream in (*ends, *stays):
                await stream.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("path", SSE_STREAMS)
def test_ending_all_sessions_ends_their_open_streams(build: Any, path: str) -> None:
    """Another process writes the end mark, so the next re-check finds it."""
    built = build()
    ticket = built.page().ticket(STREAM_NAMES[path])

    async def scenario() -> None:
        stream = Stream(built.app, path, query=ticket)
        by_bearer = Stream(built.app, path, headers=BEARER)
        try:
            await _opened(stream, by_bearer)
            assert not await stream.ends_within(0.2)
            link_files.end_all_sessions(built.links)
            assert await stream.ends_within(WAIT_S), "still open after --end-sessions"
            assert not await by_bearer.ends_within(0.2), "a script's own stream was ended"
        finally:
            await stream.close()
            await by_bearer.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("name", SOCKETS)
@pytest.mark.parametrize("how", ["sign out", "end sessions"])
def test_an_open_socket_is_closed_with_its_session(build: Any, name: str, how: str) -> None:
    """Both WebSocket routes hand what opened them to ``watch_socket``, which closes them."""
    built = build("30" if how == "sign out" else "0.05")
    page = built.page()
    auth = built.app.state.stream_auth
    credential = auth.open(
        SOCKETS[name], token=None, ticket=page.ticket(name).removeprefix("ticket=")
    )

    async def scenario() -> None:
        closed: asyncio.Future[int] = asyncio.get_running_loop().create_future()

        class Socket:
            async def close(self, code: int) -> None:
                closed.set_result(code)

        stop = auth.watch_socket(Socket(), credential)
        try:
            await asyncio.sleep(0.2)
            assert not closed.done(), "closed while signed in"
            if how == "sign out":
                out = Stream(
                    built.app, "/api/session", method="DELETE", headers=page.raw_headers()
                )
                assert await out.started() == 200
            else:
                link_files.end_all_sessions(built.links)
            assert await asyncio.wait_for(closed, WAIT_S) == 4401
        finally:
            stop()

    asyncio.run(scenario())


def test_a_time_limit_leaves_an_open_stream_and_sign_out_still_ends_it(build: Any) -> None:
    built = build()
    page = built.page()
    ticket = page.ticket("runs")

    async def scenario() -> None:
        stream = Stream(built.app, "/api/runs/stream", query=ticket)
        try:
            await _opened(stream)
            built.now += SESSION_TTL_S + 1
            assert not await stream.ends_within(0.3), "a time limit ended an open stream"
            out = Stream(built.app, "/api/session", method="DELETE", headers=page.raw_headers())
            assert await out.started() == 200
            assert await stream.ends_within(WAIT_S), "still open after sign-out"
        finally:
            await stream.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("away", [0.0, SESSION_IDLE_TTL_S], ids=["signed in", "timed out"])
def test_signing_in_again_keeps_the_stream_and_the_later_sign_out_ends_it(
    build: Any, away: float
) -> None:
    built = build()
    page = built.page()
    before = page.stream()
    built.now += away
    page.sign_in()  # a second link in the same browser
    after = page.stream()
    assert before.is_active()
    assert page.sign_out() == 200
    assert (before.is_active(), after.is_active()) == (False, False)


@pytest.mark.parametrize("away", [0.0, SESSION_IDLE_TTL_S], ids=["signed in", "timed out"])
def test_signing_in_with_another_token_ends_what_the_old_sign_in_left_open(
    build: Any, away: float
) -> None:
    """Else an admin stream survives the switch to a read-only sign-in, and its sign-out."""
    built = build()
    token_store.issue("viewer", READ_TOKEN, "read")
    page, other = built.page(), built.page()
    mine, theirs, viewer = page.stream(), other.stream(), page.viewer_token()
    built.now += away
    page.sign_in(READ_TOKEN)
    assert not mine.is_active()
    assert token_store.find_active(viewer) is None
    assert theirs.is_active(), "another browser's stream was ended"
    assert page.stream().is_active()


def test_that_sign_in_ends_the_open_stream_at_once(build: Any) -> None:
    built = build("30")  # no interval is waited for
    token_store.issue("viewer", READ_TOKEN, "read")
    page = built.page()
    ticket = page.ticket("runs")

    async def scenario() -> None:
        stream = Stream(built.app, "/api/runs/stream", query=ticket)
        try:
            await _opened(stream)
            built.sessions.open(READ_TOKEN, page_key=page.headers["x-nova-session"])
            assert await stream.ends_within(WAIT_S), "the old sign-in's stream is still open"
        finally:
            await stream.close()

    asyncio.run(scenario())


def test_a_refused_sign_in_ends_nothing(build: Any) -> None:
    built = build()
    page = built.page()
    stream = page.stream()
    wrong = page.headers | {"authorization": "Bearer " + "x" * 43}
    assert page.client.post("/api/session", json={}, headers=wrong).status_code == 401
    assert stream.is_active()
    assert page.client.get("/api/stats", headers=page.headers).status_code == 200


def test_signing_in_without_the_page_key_leaves_the_old_sign_in(build: Any) -> None:
    """The cookie is no proof (another port receives it), so the server cannot tell."""
    built = build()
    page = built.page()
    stream = page.stream()
    page.headers["x-nova-session"] = "new"
    page.sign_in()
    assert page.sign_out() == 200
    assert stream.is_active()


def test_an_ended_sign_in_is_not_taken_up_again(build: Any) -> None:
    built = build()
    page = built.page()
    old, key = page.stream(), page.headers["x-nova-session"]
    assert page.sign_out() == 200
    page.sign_in()  # still sends the old key
    assert page.headers["x-nova-session"] != key
    assert (old.is_active(), page.stream().is_active()) == (False, True)


@pytest.mark.parametrize("cookie", ["replaced", "none"])
def test_sign_out_by_the_page_key_ends_the_session_that_took_over(
    build: Any, cookie: str
) -> None:
    """Sent with the cookie of the session that a sign-in in another tab just replaced."""
    built = build()
    page = built.page()
    late = built.page()
    late.headers = dict(page.headers)
    late.client.cookies.clear()
    if cookie == "replaced":
        late.client.cookies.update(page.client.cookies)
    page.sign_in()
    stream = page.stream()

    assert late.sign_out() == 200

    assert not stream.is_active()
    assert page.client.get("/api/stats", headers=page.headers).status_code == 401


@pytest.mark.parametrize("away", [0.0, SESSION_IDLE_TTL_S], ids=["signed in", "timed out"])
def test_sign_out_ends_the_sign_in_of_its_page_key_and_no_other(build: Any, away: float) -> None:
    """The browser's cookie is by now that of a sign-in in another tab."""
    built = build()
    first = built.page()
    old, viewer = first.stream(), first.viewer_token()
    built.now += away
    second = built.page()
    new = second.stream()
    first.client.cookies.clear()
    first.client.cookies.update(second.client.cookies)

    res = first.client.delete("/api/session", headers=first.headers)

    assert res.status_code == 200, res.text
    assert "set-cookie" not in res.headers, "the other tab's cookie was cleared"
    assert not old.is_active()
    assert token_store.find_active(viewer) is None
    assert new.is_active()
    assert second.client.get("/api/stats", headers=second.headers).status_code == 200
    # Again, there is nothing left to end: not a success.
    assert first.client.delete("/api/session", headers=first.headers).status_code == 403


def test_sign_out_with_an_unknown_page_key_ends_nothing(build: Any) -> None:
    built = build()
    page = built.page()
    viewer, stream = page.viewer_token(), page.stream()
    wrong = page.headers | {"x-nova-session": "A" * 43}
    assert page.client.delete("/api/session", headers=wrong).status_code == 403
    assert stream.is_active()
    assert token_store.find_active(viewer) is not None


# ---------- viewer tokens ----------


def test_sign_out_revokes_the_viewer_tokens_of_that_session_only(
    build: Any, tmp_path: Path
) -> None:
    built = build()
    page, other = built.page(), built.page()
    mine = [page.viewer_token(), page.viewer_token()]
    fingerprints = {token_store.fingerprint(token) for token in mine}
    minted = page.client.post("/api/topology/credential", headers=BEARER).json()["token"]
    kept = [other.viewer_token(), minted]

    assert page.sign_out() == 200

    assert [token_store.find_active(t) for t in mine] == [None, None]
    assert all(token_store.find_active(t) is not None for t in kept)
    records = [json.loads(line) for line in (tmp_path / "audit.jsonl").read_text().splitlines()]
    revoked = [r for r in records if r["action"] == "revoke_topology_credential"]
    assert {r["args"]["fingerprint"] for r in revoked} == fingerprints
    assert not any(t in (tmp_path / "audit.jsonl").read_text() for t in mine)


@pytest.mark.parametrize("gone", ["at its time limit", "pushed out by newer sessions"])
def test_sign_out_revokes_the_viewer_tokens_of_a_session_already_gone(
    build: Any, gone: str
) -> None:
    """No stream is open, so only the viewer token is left of the session."""
    built = build()
    page = built.page()
    if gone == "at its time limit":
        end = built.now + SESSION_TTL_S
        while built.now + SESSION_IDLE_TTL_S < end:  # in use, so that it does not idle out
            built.now += SESSION_IDLE_TTL_S - 1
            assert page.client.get("/api/stats", headers=page.headers).status_code == 200
        built.now = end - 60
        viewer = page.viewer_token()
        built.now += 61
    else:
        viewer = page.viewer_token()
        for _ in range(MAX_SESSIONS_PER_SUBJECT):
            built.page()
    assert page.client.get("/api/stats", headers=page.headers).status_code == 401
    assert token_store.find_active(viewer) is not None

    assert page.sign_out() == 200

    assert token_store.find_active(viewer) is None


def test_a_session_that_is_gone_is_let_go_once_its_viewer_tokens_expired(build: Any) -> None:
    built = build()
    page = built.page()
    page.viewer_token()
    built.now += SESSION_IDLE_TTL_S
    assert not built.sessions.has(page.client.cookies.get(next(iter(page.client.cookies.keys()))))
    assert not built.sessions._holding_tokens
    assert not built.sessions._sign_ins


def test_sign_out_ends_the_streams_of_a_viewer_token_at_once(build: Any) -> None:
    built = build("30")
    page = built.page()
    viewer = {"host": HOST, "authorization": f"Bearer {page.viewer_token()}"}

    async def scenario() -> None:
        stream = Stream(built.app, "/metrics/stream", headers=viewer)
        try:
            await _opened(stream)
            out = Stream(built.app, "/api/session", method="DELETE", headers=page.raw_headers())
            assert await out.started() == 200
            assert await stream.ends_within(WAIT_S), "the viewer's stream is still open"
        finally:
            await stream.close()

    asyncio.run(scenario())


def test_a_viewer_token_minted_while_signing_out_is_not_handed_out(
    build: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    built = build()
    page = built.page()
    issue = token_store.issue
    issued: list[str] = []

    def end_first(label: str, token: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
        link_files.end_all_sessions(built.links)
        issued.append(token)
        return issue(label, token, *args, **kwargs)

    monkeypatch.setattr(token_store, "issue", end_first)
    res = page.client.post("/api/topology/credential", headers=page.headers)

    assert res.status_code == 401
    assert issued[0] not in res.text
    assert token_store.find_active(issued[0]) is None


def test_sign_out_succeeds_when_the_token_store_cannot_be_written(
    build: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The session has ended by then: an error would tell the user it had not."""
    built = build()
    page = built.page()
    page.viewer_token()

    def refuse(*_: Any) -> None:
        raise OSError("read-only")

    monkeypatch.setattr(token_store, "_write_lines", refuse)
    assert page.sign_out() == 200
    assert page.client.get("/api/stats", headers=page.headers).status_code == 401
    assert "topology viewer" in caplog.text
