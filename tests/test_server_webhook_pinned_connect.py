"""A webhook delivery connects to an address its SSRF check approved.

The delivery path checked the target by resolving the host, then handed the URL
to the HTTP client, which resolved the name a second time. A resolver that
answers differently on the second lookup was therefore never checked. The host
is now resolved once; the POST goes to one of those addresses, with the ``Host``
header and the TLS server name still naming the original host.
"""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest

from novafabric.events.sinks import WebhookSink
from novafabric.server import webhooks as store
from novafabric.server.webhook_dispatch import DispatchConfig, WebhookDispatcher

FAST_SCHEDULE = (0.0, 0.0, 0.0, 0.0, 0.0)
NAME = "rebind.example.test"
_REAL_GETADDRINFO = socket.getaddrinfo


@pytest.fixture(autouse=True)
def _tmp_audit_log(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    # Pinning applies to direct connections only; a proxy in the runner's
    # environment would route these deliveries by name instead.
    for var in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy",
                "all_proxy"):
        monkeypatch.delenv(var, raising=False)


def _info(addr: str, port: int | None) -> tuple[Any, ...]:
    family = socket.AF_INET6 if ":" in addr else socket.AF_INET
    return (family, socket.SOCK_STREAM, 6, "", (addr, port or 0))


class _FlippingResolver:
    """Answers *first* for the first *honest* lookups of NAME, then *later*.

    IP literals resolve to themselves through the real resolver, so a client
    that connects to an address literal never sees the flip.
    """

    def __init__(self, first: list[str], later: list[str], honest: int = 1) -> None:
        self.first, self.later, self.honest = first, later, honest
        self.calls = 0

    def __call__(self, host: Any, port: Any, *args: Any, **kwargs: Any) -> list[Any]:
        if host != NAME:
            return _REAL_GETADDRINFO(host, port, *args, **kwargs)
        self.calls += 1
        answer = self.first if self.calls <= self.honest else self.later
        return [_info(a, port) for a in answer]


# ---------------------------------------------------------------------------
# resolve_delivery_target: one lookup, checked, returned
# ---------------------------------------------------------------------------


def test_the_checked_answer_is_the_one_returned(monkeypatch: pytest.MonkeyPatch) -> None:
    resolver = _FlippingResolver(first=["93.184.216.34"], later=["169.254.169.254"])
    monkeypatch.setattr(socket, "getaddrinfo", resolver)
    target = store.resolve_delivery_target(f"https://{NAME}/hook")
    assert target.addresses == ("93.184.216.34",)
    assert resolver.calls == 1


def test_any_internal_address_in_the_answer_refuses_the_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        socket, "getaddrinfo", _FlippingResolver(first=["93.184.216.34", "10.0.0.5"], later=[])
    )
    with pytest.raises(store.InvalidWebhookUrlError, match="10.0.0.5"):
        store.resolve_delivery_target(f"https://{NAME}/hook")


def test_an_unresolvable_name_is_refused_not_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    def _fail(*_args: Any, **_kwargs: Any) -> list[Any]:
        raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")

    monkeypatch.setattr(socket, "getaddrinfo", _fail)
    with pytest.raises(store.InvalidWebhookUrlError, match="could not be resolved"):
        store.resolve_delivery_target(f"https://{NAME}/hook")


def test_an_ip_literal_needs_no_pin_and_is_still_checked() -> None:
    assert store.resolve_delivery_target("https://93.184.216.34/hook").addresses == ()
    with pytest.raises(store.InvalidWebhookUrlError, match="169.254.169.254"):
        store.resolve_delivery_target("https://169.254.169.254/latest/meta-data")


def test_the_operator_opt_in_does_no_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    def _never(*_args: Any, **_kwargs: Any) -> list[Any]:
        raise AssertionError("allow_internal_targets must not resolve the host")

    monkeypatch.setattr(socket, "getaddrinfo", _never)
    target = store.resolve_delivery_target(f"https://{NAME}/hook", allow_internal_targets=True)
    assert target.addresses == ()


def test_scheme_rules_still_apply() -> None:
    with pytest.raises(store.InvalidWebhookUrlError, match="http:// is only allowed"):
        store.resolve_delivery_target(f"http://{NAME}/hook")


# ---------------------------------------------------------------------------
# WebhookSink: connects to the pinned address, names the original host
# ---------------------------------------------------------------------------


def test_the_post_goes_to_the_pinned_address_under_the_original_name() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    sink = WebhookSink(
        f"https://{NAME}:8443/hook?x=1",
        max_retries=0,
        connect_addresses=("93.184.216.34",),
        transport=httpx.MockTransport(handler),
    )
    result = sink.deliver({}, body=b"{}")
    assert result.ok is True
    (request,) = seen
    assert request.url.host == "93.184.216.34"
    assert request.url.port == 8443
    assert request.url.path == "/hook"
    assert request.url.query == b"x=1"
    assert request.headers["Host"] == f"{NAME}:8443"
    assert request.extensions["sni_hostname"] == NAME


def test_an_ipv6_pin_is_bracketed_and_http_sends_no_sni() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(204)

    sink = WebhookSink(
        f"http://{NAME}/hook",
        max_retries=0,
        connect_addresses=("2606:4700:4700::1111",),
        transport=httpx.MockTransport(handler),
    )
    assert sink.deliver({}, body=b"{}").ok is True
    (request,) = seen
    assert request.url.host == "2606:4700:4700::1111"
    assert request.headers["Host"] == NAME
    assert "sni_hostname" not in request.extensions


def test_a_refused_connection_falls_back_to_the_next_approved_address() -> None:
    tried: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        tried.append(request.url.host)
        if request.url.host == "::1":
            raise httpx.ConnectError("connection refused", request=request)
        return httpx.Response(200)

    sink = WebhookSink(
        "http://localhost:9/hook",
        max_retries=0,
        connect_addresses=("::1", "127.0.0.1"),
        transport=httpx.MockTransport(handler),
    )
    assert sink.deliver({}, body=b"{}").ok is True
    assert tried == ["::1", "127.0.0.1"]


def test_every_address_refusing_is_a_failed_delivery() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    sink = WebhookSink(
        f"https://{NAME}/hook",
        max_retries=0,
        connect_addresses=("93.184.216.34", "93.184.216.35"),
        transport=httpx.MockTransport(handler),
    )
    result = sink.deliver({}, body=b"{}")
    assert result.ok is False
    assert result.attempts == 1


# ---------------------------------------------------------------------------
# End to end: the dispatcher never reaches the second answer
# ---------------------------------------------------------------------------


@pytest.fixture
def receiver() -> Iterator[tuple[ThreadingHTTPServer, list[dict[str, Any]]]]:
    received: list[dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 - http.server API
            length = int(self.headers.get("Content-Length", 0))
            received.append({"body": self.rfile.read(length), "headers": dict(self.headers)})
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server, received
    server.shutdown()
    server.server_close()


def test_a_rebinding_resolver_never_redirects_a_delivery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    receiver: tuple[ThreadingHTTPServer, list[dict[str, Any]]],
) -> None:
    """Two honest answers (registration, delivery check), then an internal one.

    Before the fix the HTTP client made a third lookup and connected to the
    internal address: the receiver got nothing. Now the delivery connects to
    the address the check approved.
    """
    from novafabric.events.model import EventType, LifecycleEvent, Subject, SubjectKind

    server, received = receiver
    port = server.server_port
    db = tmp_path / "registry.db"
    # 192.0.2.1 (TEST-NET-1) never answers; a connect to it would time out.
    resolver = _FlippingResolver(first=["127.0.0.1"], later=["192.0.2.1"], honest=2)
    monkeypatch.setattr(socket, "getaddrinfo", resolver)
    url = f"http://{NAME}:{port}/hook"
    _, record = store.create_webhook(url, actor="test", db_path=db, allow_insecure_url=True)

    d = WebhookDispatcher(
        db_path=db,
        config=DispatchConfig(
            schedule_s=FAST_SCHEDULE, timeout_s=2.0, max_attempts=1, allow_insecure_url=True
        ),
    )
    d.start()
    try:
        d.enqueue_event(
            LifecycleEvent(
                type=EventType.CAPSULE_CREATED,
                subject=Subject(kind=SubjectKind.CAPSULE, ref="run-rebind"),
                payload={"status": "success"},
            )
        )
        end = time.monotonic() + 8.0
        while time.monotonic() < end and not store.list_deliveries(
            record["hook_id"], status="delivered", db_path=db
        ):
            time.sleep(0.02)
    finally:
        d.stop()

    assert len(received) == 1
    assert received[0]["headers"]["Host"] == f"{NAME}:{port}"
    assert resolver.calls == 2  # registration + the delivery check; no third lookup


class _UnreadReply(httpx.SyncByteStream):
    def __iter__(self) -> Iterator[bytes]:
        raise AssertionError("the receiver's reply body was read")


@pytest.mark.parametrize("status", [200, 500])
def test_the_reply_body_is_not_read(status: int) -> None:
    sink = WebhookSink(
        f"https://{NAME}/hook",
        max_retries=0,
        transport=httpx.MockTransport(lambda _: httpx.Response(status, stream=_UnreadReply())),
    )
    result = sink.deliver({}, body=b"{}")
    assert (result.ok, result.status_code) == (status == 200, status)
