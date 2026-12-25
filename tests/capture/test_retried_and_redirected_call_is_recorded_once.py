"""A retried or redirected HTTP call is recorded once, with its final status.

urllib3 retries and follows redirects by calling ``self.urlopen`` again, and
``requests`` follows redirects by calling ``self.send`` again. Both landed back in
the capture hook, so a 503 that was retried read as two successful calls and no
503. The other HTTP hooks (httpx, aiohttp) record one record per call the workload
made; these two now do the same.

A redirect that leaves the asked origin is listed too, as a network event per hop.
"""

from __future__ import annotations

import asyncio
import json
import pickle
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import aiohttp
import httpx
import pytest
import requests
import urllib3
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.event_recorder import EventRecorder, set_current_recorder
from novafabric.capture.hooks._aiohttp import AiohttpHook
from novafabric.capture.hooks._httpx import HttpxHook
from novafabric.capture.hooks._requests import RequestsHook
from novafabric.capture.hooks._url_registry import UrlRegistry, UrlRegistryEntry
from novafabric.capture.hooks._urllib3 import Urllib3Hook

RUN_ID = "01HXTEST000000000000000000"
BODY = b'{"model":"m","messages":[]}'


#: Values a scan may not name: a server-chosen query is dropped whole.
_UNLISTED = ("one-time" + "-ticket-value", "scoped" + "-credential-value")
_SENT_QUERY = (
    f"?ticket={_UNLISTED[0]}&x-goog-credential={_UNLISTED[1]}&sig=abc#state={_UNLISTED[0]}"
)


class _Handler(BaseHTTPRequestHandler):
    """``/v1/flaky`` 503 then 200, ``/v1/down`` always 503, ``/v1/drop`` closes the
    first connection unanswered, ``/v1/moved`` 307 to ``/v1/ok``, ``/v1/gone`` 307
    to ``/v1/down``. ``/v1/away`` 307 to ``other`` (a second server), with a
    password, a query and a fragment in the URL; ``/v1/here`` 307 to ``/v1/ok`` with
    the same query; ``/v1/far`` 307 to ``other``'s
    ``/v1/moved``, so the chain has two hops there. ``/v1/back`` 307 to the first
    server (``home``), with the same query; ``/v1/back2`` to its ``/v1/here``."""

    protocol_version = "HTTP/1.1"
    seen: list[str] = []
    other: str = ""
    home: str = ""

    def do_POST(self) -> None:  # noqa: N802 -- http.server's name
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        first = self.path not in self.seen
        self.seen.append(self.path)
        away = {
            "/v1/away": self.other.replace("//", "//user:" + "pw@") + "/v1/flaky" + _SENT_QUERY,
            "/v1/far": self.other + "/v1/moved",
            "/v1/back": self.home + "/v1/ok" + _SENT_QUERY,
            "/v1/back2": self.home + "/v1/here" + _SENT_QUERY,
        }.get(self.path)
        if self.path == "/v1/drop" and first:
            self.close_connection = True
            return
        status, location = 200, None
        if self.path == "/v1/down" or (self.path == "/v1/flaky" and first):
            status = 503
        elif self.path in ("/v1/moved", "/v1/gone"):
            status, location = 307, "/v1/ok" if self.path == "/v1/moved" else "/v1/down"
        if self.path.partition("?")[0] == "/v1/here":
            status, location = 307, "/v1/ok" + _SENT_QUERY
        if away is not None:
            status, location = 307, away
        self.send_response(status)
        if location:
            self.send_header("Location", location)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *_args: Any) -> None:
        pass


class _Capture:
    def __init__(self, base: str, other: str, capsule_dir: Path) -> None:
        self.base = base
        self.other = other
        self._dir = capsule_dir

    def _lines(self, name: str) -> list[dict[str, Any]]:
        path = self._dir / name
        text = path.read_text() if path.exists() else ""
        return [json.loads(line) for line in text.splitlines() if line.strip()]

    def written(self) -> str:
        """Everything recorded, both streams."""
        return json.dumps(
            self._lines("network_events.jsonl") + self._lines("model-calls.jsonl")
        )

    def calls(self) -> list[str]:
        return [r["status"] for r in self._lines("model-calls.jsonl")]

    def network(self) -> list[tuple[str, int | None]]:
        return [
            (e["url"].removeprefix(self.base), e["status_code"])
            for e in self._lines("network_events.jsonl")
        ]


@contextmanager
def _captured(tmp_path: Path) -> Iterator[_Capture]:
    """A local server registered as a model host, with the HTTP hooks installed, and a
    second one (another port, so another origin) that is not registered."""
    _Handler.seen = []
    servers = [ThreadingHTTPServer(("127.0.0.1", 0), _Handler) for _ in range(2)]
    for server in servers:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    base, other = (f"http://127.0.0.1:{s.server_address[1]}" for s in servers)
    _Handler.other, _Handler.home = other, base
    registry = UrlRegistry(patterns=[UrlRegistryEntry(match=base, gen_ai_system="openai")])
    writer = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path)
    writer.open()
    set_current_recorder(EventRecorder(writer.capsule_dir, RUN_ID, RUN_ID))
    hooks = [
        Urllib3Hook(writer=writer, parent_span_id="0" * 16, registry=registry),
        RequestsHook(writer=writer, parent_span_id="0" * 16, registry=registry),
        HttpxHook(writer=writer, parent_span_id="0" * 16, registry=registry),
        AiohttpHook(writer=writer, parent_span_id="0" * 16, registry=registry),
    ]
    for hook in hooks:
        hook.install()
    try:
        yield _Capture(base, other, writer.capsule_dir)
    finally:
        for hook in reversed(hooks):
            hook.uninstall()
        set_current_recorder(None)
        for server in servers:
            server.shutdown()
            server.server_close()


def _retry(**kwargs: Any) -> Retry:
    return Retry(total=2, status_forcelist=[503], allowed_methods=None, **kwargs)


def _session(**adapter: Any) -> requests.Session:
    session = requests.Session()
    session.trust_env = False
    if adapter:
        session.mount("http://", HTTPAdapter(**adapter))
    return session


def _urlopen(base: str, path: str, **kwargs: Any) -> Any:
    host, port = base.removeprefix("http://").split(":")
    pool = urllib3.HTTPConnectionPool(host, int(port))
    return pool.urlopen("POST", path, body=BODY, **kwargs)


@pytest.mark.parametrize("path", ["/v1/flaky", "/v1/drop", "/v1/moved"])
def test_urllib3_retry_or_redirect_is_one_call(tmp_path: Path, path: str) -> None:
    with _captured(tmp_path) as cap:
        assert _urlopen(cap.base, path, retries=_retry()).status == 200
        assert cap.calls() == ["success"]
        assert cap.network() == [(path, 200)]


def test_urllib3_exhausted_retries_are_one_failed_call(tmp_path: Path) -> None:
    with _captured(tmp_path) as cap:
        returned = _urlopen(cap.base, "/v1/down", retries=_retry(raise_on_status=False))
        assert returned.status == 503
        with pytest.raises(urllib3.exceptions.MaxRetryError):
            _urlopen(cap.base, "/v1/down", retries=_retry())
        assert cap.calls() == ["error", "error"]
        assert cap.network() == [("/v1/down", 503), ("/v1/down", 599)]


@pytest.mark.parametrize("preload", [True, False])
@pytest.mark.parametrize("path,answer", [("/v1/moved", 200), ("/v1/gone", 503)])
def test_urllib3_pool_manager_redirect_is_one_call(
    tmp_path: Path, path: str, answer: int, preload: bool,
) -> None:
    """``PoolManager`` follows redirects above ``urlopen``: still one call, with the
    status of the last answer and not of the redirect."""
    with _captured(tmp_path) as cap:
        response = urllib3.PoolManager().request(
            "POST", cap.base + path, body=BODY, preload_content=preload)
        response.read()
        assert response.status == answer
        assert len(_Handler.seen) == 2
        assert cap.calls() == ["success" if answer == 200 else "error"]
        assert cap.network() == [(path, answer)]


def test_urllib3_pool_manager_giving_up_on_redirects_is_a_failed_call(tmp_path: Path) -> None:
    with _captured(tmp_path) as cap:
        with pytest.raises(urllib3.exceptions.MaxRetryError):
            urllib3.PoolManager().request(
                "POST", cap.base + "/v1/moved", body=BODY, retries=Retry(redirect=0))
        assert cap.calls() == ["error"]
        assert cap.network() == [("/v1/moved", 599)]


def test_urllib3_pool_manager_records_two_calls_as_two(tmp_path: Path) -> None:
    """The second reuses the ``Retry`` of the first, with a redirect in its history."""
    with _captured(tmp_path) as cap:
        manager = urllib3.PoolManager()
        first = manager.request("POST", cap.base + "/v1/moved", body=BODY)
        manager.request("POST", cap.base + "/v1/moved", body=BODY, retries=first.retries)
        assert cap.calls() == ["success", "success"]
        assert cap.network() == [("/v1/moved", 200), ("/v1/moved", 200)]


def test_urllib3_pool_manager_call_made_during_a_redirect_is_still_recorded(
    tmp_path: Path,
) -> None:
    with _captured(tmp_path) as cap:
        manager = urllib3.PoolManager()

        class _Refreshing(Retry):
            def increment(self, *args: Any, **kwargs: Any) -> Retry:
                manager.request("POST", cap.base + "/v1/other", body=BODY)
                return super().increment(*args, **kwargs)

        manager.request("POST", cap.base + "/v1/moved", body=BODY, retries=_Refreshing(3))
        assert cap.calls() == ["success", "success"]
        assert cap.network() == [("/v1/other", 200), ("/v1/moved", 200)]


def test_urllib3_request_made_while_retrying_is_still_recorded(tmp_path: Path) -> None:
    """Only urllib3's own re-entry is skipped, not the workload's requests."""
    with _captured(tmp_path) as cap:
        host, port = cap.base.removeprefix("http://").split(":")
        pool = urllib3.HTTPConnectionPool(host, int(port), maxsize=2)

        class _Refreshing(Retry):
            def sleep(self, response: Any = None) -> None:
                pool.urlopen("POST", "/v1/ok", body=BODY, retries=False)

        retries = _Refreshing(total=2, status_forcelist=[503], allowed_methods=None)
        assert pool.urlopen("POST", "/v1/flaky", body=BODY, retries=retries).status == 200
        assert cap.network() == [("/v1/ok", 200), ("/v1/flaky", 200)]


@pytest.mark.parametrize("path,status", [("/v1/moved", "success"), ("/v1/gone", "error")])
def test_requests_redirect_is_one_call(tmp_path: Path, path: str, status: str) -> None:
    with _captured(tmp_path) as cap:
        response = _session().post(cap.base + path, data=BODY)
        assert [r.status_code for r in response.history] == [307]
        assert cap.calls() == [status]
        assert cap.network() == [(path, response.status_code)]


def test_requests_over_urllib3_retry_is_one_call(tmp_path: Path) -> None:
    with _captured(tmp_path) as cap:
        session = _session(max_retries=_retry())
        assert session.post(cap.base + "/v1/flaky", data=BODY).status_code == 200
        assert cap.calls() == ["success"]
        assert cap.network() == [("/v1/flaky", 200)]


def test_requests_call_made_during_a_redirect_is_still_recorded(tmp_path: Path) -> None:
    with _captured(tmp_path) as cap:
        session = _session()

        def on_response(response: requests.Response, **_kwargs: Any) -> None:
            if response.url.endswith("/v1/ok"):
                _session().post(cap.base + "/v1/other", data=BODY)

        session.post(cap.base + "/v1/moved", data=BODY, hooks={"response": on_response})
        assert cap.network() == [("/v1/other", 200), ("/v1/moved", 200)]


def test_requests_redirect_followed_by_hand_records_each_hop(tmp_path: Path) -> None:
    with _captured(tmp_path) as cap:
        session = _session()
        first = session.post(cap.base + "/v1/moved", data=BODY, allow_redirects=False)
        assert first.next is not None
        session.send(first.next)
        assert cap.network() == [("/v1/moved", 307), ("/v1/ok", 200)]


#: ``/v1/away`` sends the call to the other server, which answers 503 then 200.
#: A hop is recorded without its query and fragment.
_HOP = "/v1/flaky"


def test_requests_redirect_to_another_host_lists_it(tmp_path: Path) -> None:
    """One call record; the other host gets one event, retry included, without the
    URL's password, query and fragment."""
    with _captured(tmp_path) as cap:
        session = _session(max_retries=_retry())
        assert session.post(cap.base + "/v1/away", data=BODY).status_code == 200
        assert cap.calls() == ["success"]
        assert cap.network() == [("/v1/away", 200), (cap.other + _HOP, 200)]


def test_requests_lists_every_hop_off_the_asked_host(tmp_path: Path) -> None:
    with _captured(tmp_path) as cap:
        assert _session().post(cap.base + "/v1/far", data=BODY).status_code == 200
        assert cap.calls() == ["success"]
        assert cap.network() == [
            ("/v1/far", 200), (cap.other + "/v1/moved", 307), (cap.other + "/v1/ok", 200),
        ]


def test_requests_redirect_to_an_unreachable_host_lists_it(tmp_path: Path) -> None:
    with _captured(tmp_path) as cap:
        _Handler.other = "http://127.0.0.1:1"  # nothing listens there
        with pytest.raises(requests.ConnectionError):
            _session().post(cap.base + "/v1/far", data=BODY)
        assert cap.calls() == ["error"]
        assert cap.network() == [("/v1/far", 599), ("http://127.0.0.1:1/v1/moved", 599)]


def test_urllib3_redirect_sent_to_another_host_lists_it(tmp_path: Path) -> None:
    """``assert_same_host=False``, as for a proxy: urllib3 sends the absolute URL."""
    with _captured(tmp_path) as cap:
        response = _urlopen(cap.base, "/v1/far", retries=_retry(), assert_same_host=False)
        assert response.status == 200
        assert cap.calls() == ["success"]
        assert cap.network() == [
            ("/v1/far", 200), (cap.other + "/v1/moved", 200),
        ]


def test_urllib3_refused_cross_host_redirect_lists_no_other_host(tmp_path: Path) -> None:
    """urllib3 raises before sending, so the other host was not contacted."""
    with _captured(tmp_path) as cap:
        with pytest.raises(urllib3.exceptions.HostChangedError):
            _urlopen(cap.base, "/v1/far", retries=_retry())
        assert cap.network() == [("/v1/far", 599)]


def _httpx_post(url: str, follow: bool = True) -> int:
    with httpx.Client(follow_redirects=follow, trust_env=False) as client:
        return client.post(url, content=BODY).status_code


def _httpx_async_post(url: str, follow: bool = True) -> int:
    async def send() -> int:
        async with httpx.AsyncClient(follow_redirects=follow, trust_env=False) as client:
            return (await client.post(url, content=BODY)).status_code

    return asyncio.run(send())


def _aiohttp_post(url: str, follow: bool = True) -> int:
    async def send() -> int:
        async with aiohttp.ClientSession() as session:
            async with session.post(url, data=BODY, allow_redirects=follow) as response:
                await response.read()
                return response.status

    return asyncio.run(send())


def _manager_post(url: str, follow: bool = True) -> int:
    manager = urllib3.PoolManager()
    return manager.request("POST", url, body=BODY, redirect=follow, retries=_retry()).status


_CLIENTS = [_httpx_post, _httpx_async_post, _aiohttp_post]


@pytest.mark.parametrize("post", _CLIENTS)
def test_followed_redirect_lists_every_hop_off_the_asked_host(
    tmp_path: Path, post: Any,
) -> None:
    with _captured(tmp_path) as cap:
        assert post(cap.base + "/v1/far") == 200
        assert cap.calls() == ["success"]
        assert cap.network() == [
            ("/v1/far", 200), (cap.other + "/v1/moved", 307), (cap.other + "/v1/ok", 200),
        ]


@pytest.mark.parametrize("post", _CLIENTS)
def test_followed_redirect_records_a_hop_without_its_query(tmp_path: Path, post: Any) -> None:
    with _captured(tmp_path) as cap:
        assert post(cap.base + "/v1/away") == 200
        assert cap.network() == [("/v1/away", 200), (cap.other + _HOP, 200)]
        assert not any(value in cap.written() for value in _UNLISTED)


def _requests_post(url: str, follow: bool = True) -> int:
    return _session().post(url, data=BODY, allow_redirects=follow).status_code


@pytest.mark.parametrize("post", [_requests_post, _manager_post])
def test_requests_and_pool_manager_record_a_hop_without_its_query(
    tmp_path: Path, post: Any,
) -> None:
    with _captured(tmp_path) as cap:
        assert post(cap.base + "/v1/away") == 200
        assert cap.network()[-1] == (cap.other + _HOP, 200)
        assert not any(value in cap.written() for value in _UNLISTED)


@pytest.mark.parametrize("post", _CLIENTS)
def test_redirect_to_an_unreachable_host_lists_it(tmp_path: Path, post: Any) -> None:
    with _captured(tmp_path) as cap:
        _Handler.other = "http://127.0.0.1:1"  # nothing listens there
        with pytest.raises((httpx.ConnectError, aiohttp.ClientConnectorError)):
            post(cap.base + "/v1/far")
        assert cap.calls() == ["error"]
        assert cap.network() == [("/v1/far", 599), ("http://127.0.0.1:1/v1/moved", 599)]


@pytest.mark.parametrize("post", [*_CLIENTS, _manager_post])
def test_redirect_not_followed_or_on_the_asked_host_adds_no_hop(
    tmp_path: Path, post: Any,
) -> None:
    with _captured(tmp_path) as cap:
        assert post(cap.base + "/v1/far", follow=False) == 307
        assert cap.network() == [("/v1/far", 307)]


@pytest.mark.parametrize("post", _CLIENTS)
def test_same_host_redirect_adds_no_hop(tmp_path: Path, post: Any) -> None:
    with _captured(tmp_path) as cap:
        assert post(cap.base + "/v1/moved") == 200
        assert cap.network() == [("/v1/moved", 200)]


def test_redirect_of_a_request_an_event_hook_makes_is_not_a_hop(tmp_path: Path) -> None:
    """The inner send is not recorded, so its redirect is not the outer call's."""
    with _captured(tmp_path) as cap:
        def on_response(response: httpx.Response) -> None:
            if response.url.path == "/v1/ok":
                _httpx_post(cap.other + "/v1/moved")

        with httpx.Client(
            follow_redirects=True, trust_env=False, event_hooks={"response": [on_response]}
        ) as client:
            assert client.post(cap.base + "/v1/moved", content=BODY).status_code == 200
        assert cap.network() == [("/v1/moved", 200)]


def test_urllib3_pool_manager_lists_hops_to_hosts_outside_the_registry(
    tmp_path: Path,
) -> None:
    with _captured(tmp_path) as cap:
        assert _manager_post(cap.base + "/v1/far") == 200
        assert cap.calls() == ["success"]
        assert cap.network() == [
            ("/v1/far", 200),(cap.other + "/v1/moved", 307), (cap.other + "/v1/ok", 200),
        ]


def test_urllib3_pool_manager_redirect_to_an_unreachable_host_lists_it(
    tmp_path: Path,
) -> None:
    with _captured(tmp_path) as cap:
        _Handler.other = "http://127.0.0.1:1"
        with pytest.raises(urllib3.exceptions.MaxRetryError):
            _manager_post(cap.base + "/v1/far")
        assert cap.calls() == ["error"]
        assert cap.network() == [("/v1/far", 599),("http://127.0.0.1:1/v1/moved", 599)]


@pytest.mark.parametrize("first", ["base:/v1/here", "other:/v1/back2"])
def test_urllib3_pool_manager_redirect_to_a_model_host_is_one_call_without_its_query(
    tmp_path: Path, first: str,
) -> None:
    """Also when the call starts outside the registry: its record is then of the first
    model host it reaches, and the redirect after that adds none."""
    with _captured(tmp_path) as cap:
        server, _, path = first.partition(":")
        assert _manager_post(getattr(cap, server) + path) == 200
        assert cap.calls() == ["success"]
        assert cap.network() == [("/v1/here", 200)]
        assert not any(value in cap.written() for value in _UNLISTED)


@pytest.mark.parametrize("post", [*_CLIENTS, _requests_post, _manager_post])
def test_redirect_from_a_host_outside_the_registry_keeps_no_query(
    tmp_path: Path, post: Any,
) -> None:
    """Whether or not the client's hook records the hop as a call of its own."""
    with _captured(tmp_path) as cap:
        assert post(cap.other + "/v1/back") == 200
        assert cap.network() in ([], [("/v1/ok", 200)])
        assert not any(value in cap.written() for value in _UNLISTED)


def test_requests_redirect_from_outside_the_registry_is_a_call(tmp_path: Path) -> None:
    with _captured(tmp_path) as cap:
        assert _requests_post(cap.other + "/v1/back") == 200
        assert (cap.calls(), cap.network()) == (["success"], [("/v1/ok", 200)])


def test_requests_redirect_followed_by_hand_keeps_no_query(tmp_path: Path) -> None:
    with _captured(tmp_path) as cap:
        session = _session()
        first = session.post(cap.base + "/v1/here", data=BODY, allow_redirects=False)
        assert first.next is not None
        session.send(first.next)
        assert cap.network() == [("/v1/here", 307), ("/v1/ok", 200)]
        assert not any(value in cap.written() for value in _UNLISTED)


def _next_after_a_timeout(cap: _Capture, session: requests.Session) -> None:
    hop = session.post(cap.base + "/v1/here", data=BODY, allow_redirects=False).next
    assert hop is not None
    real, sent = session.get_adapter(cap.base).send, []

    def times_out_once(*args: Any, **kwargs: Any) -> Any:
        sent.append(1)
        if len(sent) == 1:
            raise requests.Timeout("no answer")
        return real(*args, **kwargs)

    session.get_adapter(cap.base).send = times_out_once  # type: ignore[method-assign]
    with pytest.raises(requests.Timeout):
        session.send(hop)
    session.send(hop)


def _request_of_a_followed_redirect(cap: _Capture, session: requests.Session) -> None:
    session.send(session.post(cap.base + "/v1/here", data=BODY).request)


def _copy_of_next(cap: _Capture, session: requests.Session) -> None:
    hop = session.post(cap.base + "/v1/here", data=BODY, allow_redirects=False).next
    assert hop is not None
    session.send(hop.copy())
    session.send(hop.copy().copy())


def _history_entry_that_was_a_hop(cap: _Capture, session: requests.Session) -> None:
    final = session.post(cap.other + "/v1/back2", data=BODY)
    assert [r.status_code for r in final.history] == [307, 307]
    session.send(final.history[1].request, allow_redirects=False)


@pytest.mark.parametrize(
    ("resend", "network"),
    [
        (_next_after_a_timeout, [("/v1/here", 307), ("/v1/ok", 599), ("/v1/ok", 200)]),
        (_request_of_a_followed_redirect, [("/v1/here", 200), ("/v1/ok", 200)]),
        (_copy_of_next, [("/v1/here", 307), ("/v1/ok", 200), ("/v1/ok", 200)]),
        (_history_entry_that_was_a_hop,
         [("/v1/here", 307), ("/v1/ok", 200), ("/v1/here", 307)]),
    ],
)
def test_requests_redirect_sent_again_is_a_call_without_its_query(
    tmp_path: Path, resend: Any, network: list[tuple[str, int]],
) -> None:
    with _captured(tmp_path) as cap:
        resend(cap, _session())
        assert cap.network() == network
        assert not any(value in cap.written() for value in _UNLISTED)


class _OwnRebuildMethod(requests.Session):
    def rebuild_method(self, prepared_request: Any, response: Any) -> None:
        pass


class _OwnRebuildAuth(requests.Session):
    def rebuild_auth(self, prepared_request: Any, response: Any) -> None:
        pass


@pytest.mark.parametrize("session_type", [_OwnRebuildMethod, _OwnRebuildAuth])
def test_requests_session_overriding_a_redirect_method_is_one_call(
    tmp_path: Path, session_type: Any,
) -> None:
    with _captured(tmp_path) as cap:
        session = session_type()
        session.trust_env = False
        assert session.post(cap.base + "/v1/here", data=BODY).status_code == 200
        assert (cap.calls(), cap.network()) == (["success"], [("/v1/here", 200)])
        assert not any(value in cap.written() for value in _UNLISTED)


def test_requests_redirect_holds_only_a_flag_and_the_hook_is_removed(tmp_path: Path) -> None:
    """The request can outlive the call and be pickled where NovaFabric is not installed."""
    methods = [
        (requests.sessions.SessionRedirectMixin, "rebuild_method"),
        (requests.sessions.SessionRedirectMixin, "rebuild_auth"),
        (requests.PreparedRequest, "copy"),
    ]
    before = [getattr(owner, name) for owner, name in methods]
    with _captured(tmp_path) as cap:
        assert [getattr(owner, name) for owner, name in methods] != before
        session = _session()
        first = session.post(cap.base + "/v1/here", data=BODY, allow_redirects=False)
        assert first.next is not None
        added = {k: v for k, v in vars(first.next).items() if "novafabric" in k}
        assert list(added.values()) == [True]
        assert not any("novafabric" in k for k in vars(first.request.copy()))
        assert b"novafabric." not in pickle.dumps(first.next)
    assert [getattr(owner, name) for owner, name in methods] == before


def test_requests_without_a_redirect_method_is_still_captured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Another ``requests`` version may lack one: the other marks still hold."""
    real = requests.sessions.SessionRedirectMixin

    class _Older:
        rebuild_method = real.rebuild_method

    monkeypatch.setattr(requests.sessions, "SessionRedirectMixin", _Older)
    with _captured(tmp_path) as cap:
        assert _requests_post(cap.base + "/v1/ok") == 200
        assert cap.network() == [("/v1/ok", 200)]
    assert not hasattr(_Older, "rebuild_auth")


def test_urllib3_pool_manager_outside_the_registry_lists_nothing(tmp_path: Path) -> None:
    with _captured(tmp_path) as cap:
        assert _manager_post(cap.other + "/v1/moved") == 200
        assert cap.calls() == []
        assert cap.network() == []


def _urlopen_post(url: str, follow: bool = True) -> int:
    base, _, path = url.partition("/v1")
    return _urlopen(base, "/v1" + path, redirect=follow).status


_EVERY_CLIENT = [_urlopen_post, _manager_post, _requests_post, *_CLIENTS]


@pytest.mark.parametrize("post", _EVERY_CLIENT)
def test_redirect_answer_that_is_not_followed_is_a_failed_call(
    tmp_path: Path, post: Any,
) -> None:
    """The model gave no answer: the record stays, and says the call failed."""
    with _captured(tmp_path) as cap:
        assert post(cap.base + "/v1/moved", follow=False) == 307
        assert cap.calls() == ["error"]
        assert cap.network() == [("/v1/moved", 307)]


@pytest.mark.parametrize("post", _EVERY_CLIENT)
def test_followed_redirect_is_one_successful_call(tmp_path: Path, post: Any) -> None:
    with _captured(tmp_path) as cap:
        assert post(cap.base + "/v1/moved") == 200
        assert cap.calls() == ["success"]
        assert cap.network() == [("/v1/moved", 200)]
