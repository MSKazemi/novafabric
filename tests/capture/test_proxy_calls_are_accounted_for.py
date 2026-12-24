"""A call that ``nova api-proxy`` records is not counted as a missing one as well.

The proxy listens on a host the URL registry does not list, so the hook in the client
counted each call through it, and the hook in the proxy's own HTTP client counted it once
more. The count is taken back only for a proxy that records into the same capsule.

Client, proxy and upstream run in one process here, with every wire hook installed.
"""
from __future__ import annotations

import asyncio
import contextlib
import http.client
import json
import threading
import time
import urllib.request
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest

from novafabric.capture import workload_health
from novafabric.capture._ulid import new_ulid
from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.event_recorder import EventRecorder, set_current_recorder
from novafabric.capture.hooks import _requests as _requests_hook
from novafabric.capture.hooks._aiohttp import AiohttpHook
from novafabric.capture.hooks._httpx import HttpxHook
from novafabric.capture.hooks._requests import RequestsHook
from novafabric.capture.hooks._unlisted_host import PROXY_ACCOUNT_HEADER
from novafabric.capture.hooks._url_registry import UrlRegistry, UrlRegistryEntry
from novafabric.capture.hooks._urllib import UrllibHook
from novafabric.capture.hooks._urllib3 import Urllib3Hook
from novafabric.capture.record_roles import read_logical_model_calls
from novafabric.capture.workload_health import (
    WORKLOAD_HEALTH_PREFIX,
    HeldCall,
    ProxyAccounts,
    answered_by_own_proxy,
    flush_workload_drops,
    merge_workload_drops,
)
from novafabric.evidence.completeness import compute_coverage
from novafabric.proxy.api_proxy import ApiProxy
from novafabric.replay._replayability_summary import assess_capsule, describe

STREAM = "model-calls.jsonl"
PATH = "/v1/chat/completions"
BODY: dict[str, Any] = {"model": "m", "messages": [{"role": "user", "content": "hi"}]}


class _Upstream:
    """A model server the registry does not list; *headers* go out with each answer."""

    def __init__(self, capsule: Path) -> None:
        self.headers: dict[str, str] = {}
        #: The proxy's counts in the capsule while each request was being answered.
        self.held: list[int] = []
        state = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                asked = json.loads(self.rfile.read(int(self.headers["content-length"])))
                state.held.append(_held(capsule))
                self.send_response(200)
                for name, value in state.headers.items():
                    self.send_header(name, value)
                if asked.get("stream"):
                    body = b'data: {"id": "c", "choices": []}\n\ndata: [DONE]\n\n'
                    self.send_header("content-type", "text/event-stream")
                else:
                    body = b'{"id": "c", "choices": []}'
                    self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"


def _held(capsule: Path) -> int:
    """How many calls the hand-off files in *capsule* count as missing now."""
    files = capsule.glob(f"{WORKLOAD_HEALTH_PREFIX}*")
    return sum(json.loads(f.read_text())["dropped_events"].get(STREAM, 0) for f in files)


@pytest.fixture
def writer(tmp_path: Path) -> CapsuleWriter:
    writer = CapsuleWriter(run_id="run1", base_dir=tmp_path)
    writer.open()
    return writer


@pytest.fixture
def recorder(writer: CapsuleWriter) -> Iterator[EventRecorder]:
    recorder = EventRecorder(capsule_dir=writer.capsule_dir, run_id="r", capsule_id="r")
    set_current_recorder(recorder)
    hooks = [
        cls(writer, "0" * 16, registry=UrlRegistry(patterns=[]))
        for cls in (RequestsHook, HttpxHook, AiohttpHook, Urllib3Hook, UrllibHook)
    ]
    for hook in hooks:
        hook.install()
    try:
        yield recorder
    finally:
        for hook in reversed(hooks):
            hook.uninstall()
        set_current_recorder(None)


@pytest.fixture
def upstream(writer: CapsuleWriter) -> Iterator[_Upstream]:
    upstream = _Upstream(writer.capsule_dir)
    yield upstream
    upstream.server.shutdown()
    upstream.server.server_close()


Answer = tuple[int, dict[str, str]]
Serve = Callable[[Callable[[], Answer]], str]


@pytest.fixture
def serve() -> Iterator[Serve]:
    """Start a server that nothing records and return its base URL. *answer* gives the
    status and headers of each reply."""
    started: list[ThreadingHTTPServer] = []

    def start(answer: Callable[[], Answer]) -> str:
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                self.rfile.read(int(self.headers.get("content-length", 0)))
                status, headers = answer()
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("content-length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            do_GET = do_POST  # noqa: N815

            def log_message(self, format: str, *args: Any) -> None:
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        started.append(server)
        return f"http://127.0.0.1:{server.server_address[1]}"

    yield start
    for server in started:
        server.shutdown()
        server.server_close()


Start = Callable[..., str]


@pytest.fixture
def start_proxy(upstream: _Upstream) -> Iterator[Start]:
    """Start a proxy to *upstream*, or to the URL *to*, and return its base URL."""
    started: list[ApiProxy] = []

    def start(
        writer: CapsuleWriter, accounts: ProxyAccounts | None, to: str = upstream.base
    ) -> str:
        proxy = ApiProxy(
            listen_host="127.0.0.1", listen_port=0, upstream_url=to,
            writer=writer, parent_span_id="0" * 16, accounts=accounts,
        )
        threading.Thread(target=proxy.run, daemon=True).start()
        deadline = time.monotonic() + 30
        while proxy._server is None and time.monotonic() < deadline:
            time.sleep(0.01)
        assert proxy._server is not None
        started.append(proxy)
        return f"http://127.0.0.1:{proxy._server.server_address[1]}"

    yield start
    for proxy in started:
        proxy._server.shutdown()


def _httpx(url: str, body: dict[str, Any]) -> None:
    httpx.post(url, json=body, follow_redirects=True)


def _httpx_async(url: str, body: dict[str, Any]) -> None:
    async def go() -> None:
        async with httpx.AsyncClient(follow_redirects=True) as client:
            await client.post(url, json=body)

    asyncio.run(go())


def _requests(url: str, body: dict[str, Any]) -> None:
    pytest.importorskip("requests").post(url, json=body)


def _aiohttp(url: str, body: dict[str, Any]) -> None:
    aiohttp = pytest.importorskip("aiohttp")

    async def go() -> None:
        async with aiohttp.ClientSession() as session:
            async with session.post(url, json=body) as reply:
                await reply.read()

    asyncio.run(go())


def _urllib3(url: str, body: dict[str, Any]) -> None:
    pytest.importorskip("urllib3").PoolManager().request("POST", url, body=json.dumps(body))


def _urllib(url: str, body: dict[str, Any]) -> None:
    request = urllib.request.Request(url, json.dumps(body).encode())
    urllib.request.urlopen(request, timeout=30).close()


def _not_hooked(url: str, body: dict[str, Any]) -> str:
    """A client no hook sees, as one that is not a Python program. Returns the token
    that came with the answer."""
    host = url.removeprefix("http://").split("/", 1)[0]
    connection = http.client.HTTPConnection(host, timeout=30)
    connection.request("POST", PATH, json.dumps(body), {"content-type": "application/json"})
    answer = connection.getresponse()
    answer.read()
    connection.close()
    return answer.headers.get(PROXY_ACCOUNT_HEADER, "")


def _under_way(capsule: Path) -> int:
    """The calls the proxy has not finished with: a file of its own counts each."""
    names = [f.name.removeprefix(WORKLOAD_HEALTH_PREFIX) for f in capsule.iterdir()]
    return sum(
        name.startswith("proxy-") and not name.startswith(("proxy-running-", "proxy-answer-"))
        for name in names
    )


#: Notified when the proxy has recorded a call.
_recorded = threading.Condition()


@pytest.fixture(autouse=True)
def _notify_when_recorded(monkeypatch: pytest.MonkeyPatch) -> None:
    release = HeldCall.release

    def notifying(held: HeldCall) -> None:
        release(held)
        with _recorded:
            _recorded.notify_all()

    monkeypatch.setattr(HeldCall, "release", notifying)


def _records(writer: CapsuleWriter) -> int:
    """The records, once the proxy has finished with every call: it writes the one of a
    stream after the last byte, or after the client left."""
    with _recorded:
        assert _recorded.wait_for(lambda: not _under_way(writer.capsule_dir), timeout=60)
    return len((writer.capsule_dir / STREAM).read_text().splitlines())


def _missing(writer: CapsuleWriter, recorder: EventRecorder) -> int:
    """What ``nova capture`` would report: the hooks' count and the proxy's."""
    merge_workload_drops(writer.capsule_dir, recorder)
    assert not list(writer.capsule_dir.glob(f"{WORKLOAD_HEALTH_PREFIX}*"))
    return recorder.drop_counts.get(STREAM, 0)


@pytest.mark.parametrize("streamed", [False, True])
@pytest.mark.parametrize(
    "client", [_httpx, _httpx_async, _requests, _aiohttp, _urllib3, _urllib, _not_hooked]
)
def test_a_call_our_proxy_records_is_not_missing(
    client: Callable[[str, dict[str, Any]], None], streamed: bool, writer: CapsuleWriter,
    recorder: EventRecorder, upstream: _Upstream, start_proxy: Start,
) -> None:
    base = start_proxy(writer, ProxyAccounts(writer.capsule_dir))
    client(base + PATH, {**BODY, "stream": True} if streamed else BODY)
    assert _records(writer) == 1
    # Counted while it was under way: a proxy killed there leaves the call counted.
    assert upstream.held == [1]
    assert _missing(writer, recorder) == 0


def test_a_call_our_proxy_cannot_record_is_missing_once(
    writer: CapsuleWriter, recorder: EventRecorder, start_proxy: Start,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(record: dict[str, Any]) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(writer, "append_model_call", refuse)
    _httpx(start_proxy(writer, ProxyAccounts(writer.capsule_dir)) + PATH, BODY)
    assert _under_way(writer.capsule_dir) == 1  # and it stays so
    assert not (writer.capsule_dir / STREAM).read_text()
    assert _missing(writer, recorder) == 1


def test_a_proxy_that_records_elsewhere_leaves_the_call_missing(
    writer: CapsuleWriter, recorder: EventRecorder, start_proxy: Start, tmp_path: Path,
) -> None:
    other = CapsuleWriter(run_id="other", base_dir=tmp_path)
    other.open()
    _httpx(start_proxy(other, ProxyAccounts(other.capsule_dir)) + PATH, BODY)
    assert (_records(other), _records(writer)) == (1, 0)
    assert _missing(writer, recorder) == 1


def test_any_other_loopback_server_leaves_the_call_missing(
    writer: CapsuleWriter, recorder: EventRecorder, upstream: _Upstream,
) -> None:
    """It may even send the header: only the marker in the capsule proves a proxy."""
    held = ProxyAccounts(writer.capsule_dir).hold()
    assert held is not None
    ours = held.vouch()
    assert ours is not None
    held.release()
    claims = ["", new_ulid(), ours[:-1], f"../{ours}", "x" * 5000]
    for claim in claims:
        upstream.headers = {PROXY_ACCOUNT_HEADER: claim}
        _httpx(upstream.base + PATH, BODY)
    assert _missing(writer, recorder) == len(claims)


def test_a_call_that_got_no_answer_is_missing(
    writer: CapsuleWriter, recorder: EventRecorder
) -> None:
    ProxyAccounts(writer.capsule_dir)
    with pytest.raises(httpx.ConnectError):
        _httpx("http://127.0.0.1:1" + PATH, BODY)
    assert _missing(writer, recorder) == 1


def test_the_proxys_own_request_to_a_listed_host_is_not_a_second_call(
    writer: CapsuleWriter, upstream: _Upstream, start_proxy: Start
) -> None:
    listed = UrlRegistry(patterns=[UrlRegistryEntry(match=upstream.base, gen_ai_system="openai")])
    hook = HttpxHook(writer, "0" * 16, registry=listed)
    hook.install()
    try:
        _not_hooked(start_proxy(writer, ProxyAccounts(writer.capsule_dir)) + PATH, BODY)
    finally:
        hook.uninstall()
    assert _records(writer) == 2  # the call, and the evidence of what went over the wire
    [call] = read_logical_model_calls(writer.capsule_dir / STREAM)
    assert call["extensions"]["io.novafabric.capture_method"] == "api-proxy"


def test_the_proxy_speaks_only_for_itself(
    writer: CapsuleWriter, upstream: _Upstream, start_proxy: Start
) -> None:
    """Outside a capture it adds nothing, and it never passes on another proxy's word."""
    upstream.headers = {PROXY_ACCOUNT_HEADER: new_ulid()}
    answer = httpx.post(start_proxy(writer, None) + PATH, json=BODY)
    assert PROXY_ACCOUNT_HEADER not in answer.headers
    assert not list(writer.capsule_dir.glob(f"{WORKLOAD_HEALTH_PREFIX}*"))


def test_a_finished_capsule_takes_no_more_files(
    writer: CapsuleWriter, recorder: EventRecorder
) -> None:
    accounts = ProxyAccounts(writer.capsule_dir)
    held = accounts.hold()
    assert held is not None
    merge_workload_drops(writer.capsule_dir, recorder)
    assert accounts.hold() is None
    assert held.vouch() is None
    assert not list(writer.capsule_dir.glob(f"{WORKLOAD_HEALTH_PREFIX}*"))


HOOKED = [_httpx, _httpx_async, _requests, _aiohttp, _urllib3, _urllib]


@pytest.mark.parametrize("client", HOOKED)
def test_an_answer_sent_again_proves_nothing(
    client: Callable[[str, dict[str, Any]], None], writer: CapsuleWriter,
    recorder: EventRecorder, start_proxy: Start, serve: Serve,
) -> None:
    """A gateway in front asks the proxy once and repeats its answer, headers and all."""
    proxy = start_proxy(writer, ProxyAccounts(writer.capsule_dir))
    kept: list[str] = []

    def gateway() -> Answer:
        if not kept:
            kept.append(_not_hooked(proxy + PATH, BODY))
        return 200, {PROXY_ACCOUNT_HEADER: kept[0]}

    base = serve(gateway)
    for _ in range(3):
        client(base + PATH, BODY)
    assert (_records(writer), _missing(writer, recorder)) == (1, 2)


def test_an_older_answer_proves_nothing(
    writer: CapsuleWriter, recorder: EventRecorder, start_proxy: Start, serve: Serve
) -> None:
    """The client it was for has no hook, so nobody used its token."""
    token = _not_hooked(start_proxy(writer, ProxyAccounts(writer.capsule_dir)) + PATH, BODY)
    time.sleep(0.01)
    _httpx(serve(lambda: (200, {PROXY_ACCOUNT_HEADER: token})) + PATH, BODY)
    assert (_records(writer), _missing(writer, recorder)) == (1, 1)


@pytest.mark.parametrize(
    ("client", "status"),
    [*((client, 307) for client in HOOKED if client is not _urllib),
     *((client, 302) for client in HOOKED)],
)
def test_a_redirect_away_from_our_proxy_leaves_the_call_missing(
    client: Callable[[str, dict[str, Any]], None], status: int, writer: CapsuleWriter,
    recorder: EventRecorder, start_proxy: Start, serve: Serve,
) -> None:
    other = serve(lambda: (200, {}))
    redirecting = serve(lambda: (status, {"location": other + PATH}))
    client(start_proxy(writer, ProxyAccounts(writer.capsule_dir), redirecting) + PATH, BODY)
    # The record is of the redirect. What answered in the end is recorded nowhere.
    assert (_records(writer), _missing(writer, recorder)) == (1, 1)


@pytest.mark.parametrize("client", [client for client in HOOKED if client is not _urllib])
def test_a_redirect_to_our_proxy_is_not_missing(
    client: Callable[[str, dict[str, Any]], None], writer: CapsuleWriter,
    recorder: EventRecorder, start_proxy: Start, serve: Serve,
) -> None:
    proxy = start_proxy(writer, ProxyAccounts(writer.capsule_dir))
    client(serve(lambda: (307, {"location": proxy + PATH})) + PATH, BODY)
    assert (_records(writer), _missing(writer, recorder)) == (1, 0)


@pytest.mark.parametrize(("sent", "missing"), [(0, 0), (1, 1), (2, 2)])
def test_a_redirect_the_workload_follows_itself(
    sent: int, missing: int, writer: CapsuleWriter, recorder: EventRecorder,
    start_proxy: Start, serve: Serve,
) -> None:
    """``response.next`` of ``requests``: each time it is sent it is an unrecorded call."""
    requests = pytest.importorskip("requests")
    other = serve(lambda: (200, {}))
    redirecting = serve(lambda: (307, {"location": other + PATH}))
    proxy = start_proxy(writer, ProxyAccounts(writer.capsule_dir), redirecting)
    with requests.Session() as session:
        answer = session.post(proxy + PATH, json=BODY, allow_redirects=False)
        for _ in range(sent):
            session.send(answer.next)
    assert (_records(writer), _missing(writer, recorder)) == (1, missing)


def _requests_retrying(url: str) -> None:
    requests = pytest.importorskip("requests")
    with requests.Session() as session:
        session.mount("http://", requests.adapters.HTTPAdapter(max_retries=_retry()))
        with contextlib.suppress(requests.RequestException):
            session.post(url, json=BODY)


def _urllib3_retrying(url: str) -> None:
    urllib3 = pytest.importorskip("urllib3")
    with contextlib.suppress(urllib3.exceptions.HTTPError):
        urllib3.PoolManager().request("POST", url, body=json.dumps(BODY), retries=_retry())


def _retry() -> Any:
    return pytest.importorskip("urllib3").Retry(
        total=2, status_forcelist=[503], allowed_methods=None, backoff_factor=0
    )


@pytest.mark.parametrize("client", [_requests_retrying, _urllib3_retrying])
@pytest.mark.parametrize(
    ("attempts", "missing"),
    [
        # (the attempt went through the proxy, its status)
        ([(False, 503), (True, 200)], 1),
        ([(True, 503), (False, 200)], 1),
        ([(True, 503), (True, 503), (True, 200)], 0),
        ([(True, 503), (True, 503), (True, 503)], 0),  # the client gives up
        ([(False, 503), (False, 503), (False, 200)], 1),  # one call
    ],
)
def test_every_answer_of_a_retried_call_must_be_accounted_for(
    client: Callable[[str], None], attempts: list[tuple[bool, int]], missing: int,
    writer: CapsuleWriter, recorder: EventRecorder, start_proxy: Start, serve: Serve,
) -> None:
    proxy = start_proxy(writer, ProxyAccounts(writer.capsule_dir))
    left = iter(attempts)

    def gateway() -> Answer:
        proxied, status = next(left)
        token = _not_hooked(proxy + PATH, BODY) if proxied else ""
        return status, {PROXY_ACCOUNT_HEADER: token} if token else {}

    client(serve(gateway) + PATH)
    assert next(left, None) is None  # every attempt was made
    recorded = sum(proxied for proxied, _ in attempts)
    assert (_records(writer), _missing(writer, recorder)) == (recorded, missing)


def test_a_request_made_while_a_call_is_sent_is_not_an_attempt_of_it(
    writer: CapsuleWriter, recorder: EventRecorder, start_proxy: Start, serve: Serve
) -> None:
    requests = pytest.importorskip("requests")
    tokens = serve(lambda: (200, {}))

    def auth(request: Any) -> Any:
        requests.post(f"{tokens}/oauth", json={"grant": "x"})
        return request

    proxy = start_proxy(writer, ProxyAccounts(writer.capsule_dir))
    requests.post(proxy + PATH, json=BODY, auth=auth)
    assert (_records(writer), _missing(writer, recorder)) == (1, 0)


def test_hand_off_files_past_the_limit_still_count(
    writer: CapsuleWriter, recorder: EventRecorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workload_health, "MAX_HANDOFF_FILES", 3)
    accounts = ProxyAccounts(writer.capsule_dir)
    calls = [accounts.hold() for _ in range(10)]
    for call in calls[:2]:  # recorded, and the client has no hook to use the token
        assert call is not None and call.vouch()
        call.release()
    assert _missing(writer, recorder) == 8


def _answer_files(writer: CapsuleWriter) -> set[str]:
    prefix = f"{WORKLOAD_HEALTH_PREFIX}proxy-answer-"
    files = writer.capsule_dir.glob(f"{prefix}*")
    return {f.name.removeprefix(prefix).removesuffix(".json") for f in files}


def test_an_answer_is_kept_for_a_client_that_is_busy(writer: CapsuleWriter) -> None:
    asked = workload_health.now_ms()
    held = ProxyAccounts(writer.capsule_dir).hold()
    assert held is not None
    tokens = [held.vouch() for _ in range(300)]
    assert all(answered_by_own_proxy(writer.capsule_dir, token, asked) for token in tokens)


def test_answers_nobody_used_do_not_pile_up(
    writer: CapsuleWriter, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = ProxyAccounts(writer.capsule_dir).hold()
    assert held is not None
    assert held.vouch() and held.vouch()
    monkeypatch.setattr(workload_health, "_UNUSED_ANSWER_KEPT_S", 0.05)
    time.sleep(0.1)
    newest = held.vouch()
    assert _answer_files(writer) == {newest}


@pytest.mark.parametrize(("used", "state"), [(True, "missing"), (False, "unknown")])
def test_past_the_limit_a_counted_call_is_not_known_to_be_missing(
    used: bool, state: str, writer: CapsuleWriter, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workload_health, "_MAX_UNUSED_ANSWERS", 3)
    asked = workload_health.now_ms()
    held = ProxyAccounts(writer.capsule_dir).hold()
    assert held is not None
    tokens = []
    for _ in range(5):
        tokens.append(held.vouch())
        if used:  # its file is gone, so it takes no place
            assert answered_by_own_proxy(writer.capsule_dir, tokens[-1], asked)
    held.release()
    assert _answer_files(writer) == (set() if used else set(tokens[2:]))

    client = EventRecorder(capsule_dir=writer.capsule_dir, run_id="r", capsule_id="r")
    client.note_drop(STREAM)
    flush_workload_drops(writer.capsule_dir, client)
    recorder = EventRecorder(capsule_dir=writer.capsule_dir, run_id="r", capsule_id="r")
    assert _missing(writer, recorder) == 1
    recorder.finalize_health()

    report = json.loads((writer.capsule_dir / "capture-health.json").read_text())
    assert report["dropped_events"] == {STREAM: 1}
    assert report.get("uncertain_events") == (None if used else {STREAM: 1})
    streams = {s.stream: s for s in compute_coverage(writer.capsule_dir, "r").streams}
    assert (streams[STREAM].state, streams[STREAM].missing) == (state, int(used))
    line = describe(assess_capsule(writer.capsule_dir, {}).as_dict())
    assert ("up to 1 model call not recorded" in line) is not used


def test_a_call_the_proxy_did_not_record_stays_missing_past_the_limit(
    writer: CapsuleWriter, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workload_health, "_MAX_UNUSED_ANSWERS", 1)
    accounts = ProxyAccounts(writer.capsule_dir)
    lost = accounts.hold()  # never released: the proxy wrote no record of it
    assert lost is not None
    assert lost.vouch() and lost.vouch() and lost.vouch()
    recorder = EventRecorder(capsule_dir=writer.capsule_dir, run_id="r", capsule_id="r")
    assert _missing(writer, recorder) == 1
    recorder.finalize_health()

    report = json.loads((writer.capsule_dir / "capture-health.json").read_text())
    assert report["dropped_events"] == {STREAM: 1}
    assert "uncertain_events" not in report


def test_a_proxy_past_the_limit_does_not_open_a_finished_capsule_again(
    writer: CapsuleWriter, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workload_health, "_MAX_UNUSED_ANSWERS", 1)
    accounts = ProxyAccounts(writer.capsule_dir)
    held = accounts.hold()
    assert held is not None
    assert held.vouch()
    say = ProxyAccounts._say_forgotten

    def finalised_first(self: ProxyAccounts) -> None:
        recorder = EventRecorder(capsule_dir=writer.capsule_dir, run_id="r", capsule_id="r")
        workload_health.merge_workload_drops(writer.capsule_dir, recorder)
        say(self)

    monkeypatch.setattr(ProxyAccounts, "_say_forgotten", finalised_first)
    assert held.vouch() is None
    assert not list(writer.capsule_dir.glob(f"{WORKLOAD_HEALTH_PREFIX}*"))
    assert accounts.hold() is None
    assert held.vouch() is None


@pytest.mark.parametrize("broken", [False, True])
def test_a_redirected_request_without_a_hash_is_sent_as_ever(
    broken: bool, writer: CapsuleWriter, recorder: EventRecorder, start_proxy: Start,
    serve: Serve, monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests = pytest.importorskip("requests")

    class Request(requests.PreparedRequest):  # type: ignore[misc, name-defined]
        def __eq__(self, other: object) -> bool:
            return isinstance(other, Request) and self.url == other.url

        def copy(self) -> Request:
            copied = Request()
            copied.__dict__.update(self.__dict__)
            return copied

    def fails(*args: Any) -> None:
        raise RuntimeError("a defect of the hook")

    if broken:
        monkeypatch.setattr(_requests_hook, "take_hop", fails)
    proxy = start_proxy(writer, ProxyAccounts(writer.capsule_dir))
    request = Request()
    request.prepare("POST", serve(lambda: (307, {"location": proxy + PATH})) + PATH,
                    headers={}, json=BODY)
    with requests.Session() as session:
        assert session.send(request).status_code == 200
    assert _records(writer) == 1
    if not broken:
        assert _missing(writer, recorder) == 0


def test_a_plain_urllib_request_without_a_hash_is_no_model_call(
    writer: CapsuleWriter, recorder: EventRecorder, serve: Serve
) -> None:
    class Request(urllib.request.Request):
        def __eq__(self, other: object) -> bool:
            return isinstance(other, Request) and self.full_url == other.full_url

    urllib.request.urlopen(Request(serve(lambda: (200, {})) + "/page"), timeout=30).close()
    assert _missing(writer, recorder) == 0


def test_a_server_that_asks_for_credentials_first_answered_no_call(
    writer: CapsuleWriter, recorder: EventRecorder, start_proxy: Start, serve: Serve
) -> None:
    requests = pytest.importorskip("requests")
    proxy = start_proxy(writer, ProxyAccounts(writer.capsule_dir))
    challenge = {"www-authenticate": 'Digest realm="r", nonce="n", qop="auth"'}
    asked = iter([True, False])

    def gateway() -> Answer:
        if next(asked):
            return 401, challenge
        return 200, {PROXY_ACCOUNT_HEADER: _not_hooked(proxy + PATH, BODY)}

    auth = requests.auth.HTTPDigestAuth("user", "word")
    assert requests.post(serve(gateway) + PATH, json=BODY, auth=auth).status_code == 200
    assert (_records(writer), _missing(writer, recorder)) == (1, 0)
