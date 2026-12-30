"""The read-only Langfuse observations import, against offline fixtures only.

No Langfuse is contacted: every request goes to an ``httpx.MockTransport`` and every
host name is answered by a fake resolver. The response shapes follow the
``/api/public/v2/observations`` contract (``data`` plus ``meta.cursor``; a page may
be empty while a cursor is present).
"""

from __future__ import annotations

import base64
import json
import socket
import ssl
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from novafabric import _checked_hosts
from novafabric._capsule_manifest import read_capsule_manifest
from novafabric.interop import langfuse_import as lf
from novafabric.interop.langfuse_import import (
    LangfuseImportError,
    ReadLimits,
    map_observations,
    read_observations,
)
from novafabric.otel.genai_ingest import write_ingest_capsule_finalized
from novafabric.trust.novaseal.local_identity import init_local_identity

# Built from two pieces so that no key-shaped literal is committed.
PUBLIC_KEY = "pk-lf-" + "fixture0000"
SECRET_KEY = "sk-lf-" + "fixture1111"
HOST = "langfuse.example.test"
BASE_URL = f"https://{HOST}"
PUBLIC_IP = "93.184.216.34"
TRACE = "trace-0001"
CANARY = "content-canary-do-not-keep"
DIGEST_KEY = b"k" * 32


@pytest.fixture(autouse=True)
def resolver(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    """Answer host names from a table; an unlisted name does not resolve."""
    table = {HOST: [PUBLIC_IP], "localhost": ["127.0.0.1"]}

    def getaddrinfo(host: str, port: Any, *args: Any, **kwargs: Any) -> list[Any]:
        if host not in table:
            raise socket.gaierror(f"unknown host {host}")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, port or 0)) for a in table[host]]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    return table


def observation(obs_id: str, kind: str = "GENERATION", **fields: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": obs_id,
        "traceId": TRACE,
        "projectId": "project-a",
        "type": kind,
        "name": f"name-{obs_id}",
        "level": "DEFAULT",
        "parentObservationId": None,
        "startTime": "2026-12-01T10:00:00.000Z",
        "endTime": "2026-12-01T10:00:01.500Z",
    }
    base.update(fields)
    return base


def page(*items: dict[str, Any], cursor: str | None = None) -> dict[str, Any]:
    meta = {} if cursor is None else {"cursor": cursor}
    return {"data": list(items), "meta": meta}


class Server:
    """Serves the given replies in order and records what was asked."""

    def __init__(self, *replies: dict[str, Any] | httpx.Response) -> None:
        self._replies = list(replies)
        self.requests: list[httpx.Request] = []
        self.transport = httpx.MockTransport(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        reply = self._replies[min(len(self.requests), len(self._replies)) - 1]
        if isinstance(reply, httpx.Response):
            return reply
        return httpx.Response(200, content=json.dumps(reply).encode("utf-8"))


def read(server: Server, base_url: str = BASE_URL, **kwargs: Any) -> lf.ObservationRead:
    kwargs.setdefault("allowed_hosts", [HOST, "localhost"])
    return read_observations(
        base_url,
        public_key=PUBLIC_KEY,
        secret_key=SECRET_KEY,
        trace_id=TRACE,
        transport=server.transport,
        **kwargs,
    )


def error_code(call: Callable[[], object]) -> str:
    with pytest.raises(LangfuseImportError) as caught:
        call()
    text = str(caught.value)
    assert SECRET_KEY not in text
    assert CANARY not in text
    return caught.value.code


# ── pagination ───────────────────────────────────────────────────────────────


def test_an_empty_page_with_a_cursor_is_not_the_end() -> None:
    server = Server(
        page(observation("a"), cursor="c1"),
        page(cursor="c2"),
        page(observation("b")),
    )

    result = read(server)

    assert [o.observation_id for o in result.observations] == ["a", "b"]
    assert result.complete
    assert result.incomplete == ()
    assert result.pages == 3
    assert [r.url.params.get("cursor") for r in server.requests] == [None, "c1", "c2"]


def test_each_request_is_a_scoped_authenticated_get_of_metadata_only() -> None:
    server = Server(page(observation("a")))

    read(server)

    (request,) = server.requests
    assert request.method == "GET"
    assert request.url.path == "/api/public/v2/observations"
    assert request.url.params["traceId"] == TRACE
    assert request.url.params["fields"] == "core,basic,model,usage"
    assert request.url.params["limit"] == "100"
    token = base64.b64encode(f"{PUBLIC_KEY}:{SECRET_KEY}".encode()).decode()
    assert request.headers["authorization"] == f"Basic {token}"
    assert request.headers["accept-encoding"] == "identity"


def test_a_base_path_is_kept() -> None:
    server = Server(page(observation("a")))

    read(server, base_url=f"{BASE_URL}/langfuse/")

    assert server.requests[0].url.path == "/langfuse/api/public/v2/observations"


def test_a_repeated_cursor_stops_the_read_as_incomplete() -> None:
    server = Server(
        page(observation("a"), cursor="c1"),
        page(observation("b"), cursor="c2"),
        page(cursor="c1"),
    )

    result = read(server)

    assert not result.complete
    assert result.incomplete == ("langfuse_cursor_repeated",)
    assert len(server.requests) == 3


@pytest.mark.parametrize(
    ("limits", "reason", "kept"),
    [
        (ReadLimits(max_pages=2), "langfuse_page_limit", 2),
        (ReadLimits(max_observations=1), "langfuse_item_limit", 1),
    ],
)
def test_a_count_limit_stops_the_read_as_incomplete(
    limits: ReadLimits, reason: str, kept: int
) -> None:
    server = Server(
        page(observation("a"), cursor="c1"),
        page(observation("b"), cursor="c2"),
        page(observation("c")),
    )

    result = read(server, limits=limits)

    assert result.incomplete == (reason,)
    assert len(result.observations) == kept
    assert len(server.requests) == kept


def test_reaching_a_limit_on_the_last_page_is_complete() -> None:
    server = Server(page(observation("a"), cursor="c1"), page(observation("b")))

    result = read(server, limits=ReadLimits(max_pages=2, max_observations=2))

    assert result.complete


def test_the_byte_limit_covers_all_pages_together() -> None:
    first = page(observation("a"), cursor="c1")
    second = page(observation("b"), cursor="c2")
    budget = len(json.dumps(first)) + len(json.dumps(second)) - 1
    server = Server(first, second, page(observation("c")))

    result = read(server, limits=ReadLimits(max_bytes=budget))

    assert result.incomplete == ("langfuse_byte_limit",)
    assert [o.observation_id for o in result.observations] == ["a"]
    assert len(server.requests) == 2


def test_the_time_limit_stops_the_read_as_incomplete(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [0.0]
    monkeypatch.setattr(lf, "time", SimpleNamespace(monotonic=lambda: now[0]))
    server = Server(page(observation("a"), cursor="c1"), page(observation("b")))
    inner = server.transport

    def slow(request: httpx.Request) -> httpx.Response:
        response = inner.handle_request(request)
        now[0] += 45.0
        return response

    server.transport = httpx.MockTransport(slow)

    result = read(server, limits=ReadLimits(max_seconds=30.0))

    assert result.incomplete == ("langfuse_time_limit",)
    assert len(server.requests) == 1


def _slow_server(answer: Callable[[socket.socket], None]) -> int:
    """A real socket on this machine that hands one accepted connection to *answer*."""
    listener = socket.create_server(("127.0.0.1", 0))

    def serve() -> None:
        with listener, listener.accept()[0] as connection:
            connection.recv(65536)
            try:
                answer(connection)
            except OSError:
                pass  # the reader closed the connection

    threading.Thread(target=serve, daemon=True).start()
    return int(listener.getsockname()[1])


def _drip(connection: socket.socket, data: bytes) -> None:
    for index in range(len(data)):
        connection.sendall(data[index : index + 1])
        time.sleep(0.2)


def _drips_headers(connection: socket.socket) -> None:
    connection.sendall(b"HTTP/1.1 200 OK\r\n")
    _drip(connection, b"X-Slow: " + b"a" * 40)


def _repeats_103(connection: socket.socket) -> None:
    for _ in range(400):
        connection.sendall(b"HTTP/1.1 103 Early Hints\r\n\r\n" * 50)
        time.sleep(0.02)


def _drips_body(connection: socket.socket) -> None:
    connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 400\r\n\r\n")
    _drip(connection, b" " * 40)


def _drips_body_until_closed(connection: socket.socket) -> None:
    # No length: a cut reply must not pass for a whole one.
    connection.sendall(b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n")
    connection.sendall(json.dumps(page(observation("a"))).encode())
    _drip(connection, b" " * 40)


@pytest.mark.parametrize(
    "answer", [_drips_headers, _repeats_103, _drips_body, _drips_body_until_closed]
)
def test_the_time_limit_bounds_a_reply_that_never_finishes(
    answer: Callable[[socket.socket], None], resolver: dict[str, list[str]]
) -> None:
    resolver["127.0.0.1"] = ["127.0.0.1"]
    port = _slow_server(answer)
    started = time.monotonic()

    result = read_observations(
        f"http://127.0.0.1:{port}",
        public_key=PUBLIC_KEY,
        secret_key=SECRET_KEY,
        trace_id=TRACE,
        allowed_hosts=["127.0.0.1"],
        limits=ReadLimits(max_seconds=1.0),
    )

    assert time.monotonic() - started < 4.0  # each drip alone lasts 8 s
    assert result.incomplete == ("langfuse_time_limit",)
    assert result.observations == ()


def _tls_server(tmp_path: Path, reply: bytes, drip: bytes = b"") -> tuple[int, Path]:
    """As :func:`_slow_server`, over TLS with a certificate of its own for ``localhost``."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "localhost")])
    now = datetime.now(timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(1)
        .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    ca, private = tmp_path / "ca.pem", tmp_path / "key.pem"
    ca.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    private.write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(ca, private)
    listener = socket.create_server(("127.0.0.1", 0))

    def serve() -> None:
        try:
            with listener, listener.accept()[0] as raw, context.wrap_socket(
                raw, server_side=True
            ) as connection:
                connection.recv(65536)
                connection.sendall(reply)
                _drip(connection, drip)
        except OSError:
            pass  # the reader refused the certificate or closed the connection

    threading.Thread(target=serve, daemon=True).start()
    return int(listener.getsockname()[1]), ca


def _read_over_tls(port: int) -> lf.ObservationRead:
    return read_observations(
        f"https://localhost:{port}",
        public_key=PUBLIC_KEY,
        secret_key=SECRET_KEY,
        trace_id=TRACE,
        allowed_hosts=["localhost"],
        limits=ReadLimits(max_seconds=1.0),
    )


def _trust(monkeypatch: pytest.MonkeyPatch, ca: Path) -> None:
    real = _checked_hosts.transport_with_deadline

    def with_test_ca(deadline: float) -> httpx.HTTPTransport:
        transport = real(deadline)
        transport._pool._ssl_context.load_verify_locations(ca)  # type: ignore[union-attr]
        return transport

    monkeypatch.setattr(lf, "transport_with_deadline", with_test_ca)


def test_a_read_over_tls_verifies_the_certificate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, resolver: dict[str, list[str]]
) -> None:
    resolver["127.0.0.1"] = ["127.0.0.1"]
    body = json.dumps(page(observation("a"))).encode()
    reply = b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body)
    port, ca = _tls_server(tmp_path, reply)
    assert error_code(lambda: _read_over_tls(port)) == "transport_error"

    port, ca = _tls_server(tmp_path, reply)
    _trust(monkeypatch, ca)
    result = _read_over_tls(port)

    assert result.complete and len(result.observations) == 1


def test_the_time_limit_holds_over_tls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, resolver: dict[str, list[str]]
) -> None:
    resolver["127.0.0.1"] = ["127.0.0.1"]
    port, ca = _tls_server(tmp_path, b"HTTP/1.1 200 OK\r\n", b"X-Slow: " + b"a" * 40)
    _trust(monkeypatch, ca)
    started = time.monotonic()

    result = _read_over_tls(port)

    assert time.monotonic() - started < 4.0
    assert result.incomplete == ("langfuse_time_limit",)


@pytest.mark.parametrize(
    "limits",
    [
        {"max_pages": 0},
        {"page_size": 0},
        {"page_size": 1001},
        {"max_observations": 0},
        {"max_bytes": 0},
        {"max_seconds": 0.0},
        {"max_seconds": float("inf")},
        {"request_timeout_s": float("nan")},
    ],
)
def test_a_limit_that_would_not_bound_the_read_is_refused(limits: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        ReadLimits(**limits)


# ── what the remote answer may say ───────────────────────────────────────────


def test_an_observation_of_another_trace_is_refused() -> None:
    server = Server(page(observation("a", traceId="someone-else")))

    assert error_code(lambda: read(server)) == "trace_mismatch"


def test_observations_of_two_projects_are_refused() -> None:
    server = Server(
        page(observation("a"), cursor="c1"),
        page(observation("b", projectId="project-b")),
    )

    assert error_code(lambda: read(server)) == "project_mismatch"


def test_the_expected_project_is_checked() -> None:
    server = Server(page(observation("a")))

    assert error_code(lambda: read(server, project_id="project-b")) == "project_mismatch"


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        b"[]",
        b'{"data": {}, "meta": {}}',
        b'{"data": []}',
        b'{"data": [], "meta": {"cursor": 7}}',
        b'{"data": [], "meta": {"cursor": ""}}',
        b'{"data": ["x"], "meta": {}}',
        b'{"data": [{"traceId": "trace-0001"}], "meta": {}}',
        b'{"data": [], "meta": {"cursor": NaN}}',
        b"[" * 100_000,
    ],
)
def test_a_malformed_reply_is_refused(body: bytes) -> None:
    server = Server(httpx.Response(200, content=body))

    assert error_code(lambda: read(server)) == "invalid_response"


@pytest.mark.parametrize(
    "reply",
    [
        page(observation("a"), cursor="\ud800"),
        page(observation("\ud800")),
        page(observation("a", projectId="p\udfff")),
        page(observation("a", parentObservationId="\ud800")),
        page(observation("a", type="\ud800")),
    ],
)
def test_text_that_cannot_be_encoded_is_an_invalid_response(reply: dict[str, Any]) -> None:
    server = Server(reply)

    assert error_code(lambda: read(server)) == "invalid_response"
    assert len(server.requests) == 1


def test_an_optional_name_that_cannot_be_encoded_is_left_out(tmp_path: Path) -> None:
    server = Server(page(observation("a", name="\ud800", model="m\udfff")))

    result = read(server)

    (only,) = result.observations
    assert (only.name, only.model) == (None, None)
    write_ingest_capsule_finalized(map_observations(result), tmp_path / "run")


def test_a_compressed_reply_is_refused_before_it_is_expanded() -> None:
    server = Server(httpx.Response(200, content=b"x", headers={"content-encoding": "x-compressed"}))

    assert error_code(lambda: read(server)) == "invalid_response"


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (401, "auth_refused"),
        (403, "auth_refused"),
        (404, "not_found"),
        (429, "rate_limited"),
        (500, "http_status"),
        (302, "http_status"),
    ],
)
def test_an_http_failure_has_a_fixed_code_and_is_not_followed(status: int, code: str) -> None:
    reply = httpx.Response(
        status, content=CANARY.encode(), headers={"location": "https://elsewhere.test/"}
    )
    server = Server(reply)

    assert error_code(lambda: read(server)) == code
    assert len(server.requests) == 1


def test_a_failure_on_a_later_page_does_not_return_a_partial_read() -> None:
    server = Server(page(observation("a"), cursor="c1"), httpx.Response(429))

    assert error_code(lambda: read(server)) == "rate_limited"


def test_a_connection_failure_has_a_fixed_code() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(CANARY, request=request)

    server = Server()
    server.transport = httpx.MockTransport(refuse)

    assert error_code(lambda: read(server)) == "transport_error"


def test_an_identical_repeat_of_an_observation_is_kept_once() -> None:
    server = Server(
        page(observation("a"), cursor="c1"),
        page(observation("a"), observation("b")),
    )

    result = read(server)

    assert [o.observation_id for o in result.observations] == ["a", "b"]
    assert result.duplicates == 1
    assert result.complete


def test_a_conflicting_repeat_of_an_observation_is_named() -> None:
    server = Server(
        page(observation("a"), cursor="c1"),
        page(observation("a", level="ERROR")),
    )

    result = read(server)

    assert [o.level for o in result.observations] == ["DEFAULT"]
    assert result.incomplete == ("langfuse_conflicting_duplicate",)


def test_content_the_server_sends_anyway_is_dropped() -> None:
    server = Server(
        page(
            observation(
                "a",
                input=CANARY,
                output=CANARY,
                metadata={"key": CANARY},
                statusMessage=CANARY,
                userId=CANARY,
                sessionId=CANARY,
                modelParameters={"stop": CANARY},
            )
        )
    )

    result = read(server)

    assert CANARY not in repr(result)
    assert CANARY not in json.dumps(lf.to_otlp_json(result))


# ── where the request may go ─────────────────────────────────────────────────


@pytest.mark.parametrize(
    "base_url",
    [
        "http://langfuse.example.test",
        "ftp://langfuse.example.test",
        "https://user:pw@langfuse.example.test",
        "https://langfuse.example.test?x=1",
        "https://langfuse.example.test#f",
        "https://langfuse.example.test:notaport",
        "https://",
        "langfuse.example.test",
    ],
)
def test_an_unsafe_base_url_is_refused_and_nothing_is_sent(base_url: str) -> None:
    server = Server(page())

    assert error_code(lambda: read(server, base_url=base_url)) == "unsafe_url"
    assert server.requests == []


@pytest.mark.parametrize(
    "address",
    [
        "10.0.0.5",
        "192.168.1.9",
        "100.64.0.1",
        "127.0.0.1",
        "169.254.169.254",
        "0.0.0.0",
        "224.0.0.1",
        "::1",
        "fc00::1",
        "fe80::1",
        "::ffff:10.0.0.5",
        "64:ff9b::a9fe:a9fe",
        "fec0::1",
        "feff::1",
    ],
)
def test_a_name_that_resolves_to_a_non_public_address_is_refused(
    address: str, resolver: dict[str, list[str]]
) -> None:
    resolver[HOST] = [PUBLIC_IP, address]
    server = Server(page())

    assert error_code(lambda: read(server)) == "unsafe_host"
    assert server.requests == []


@pytest.mark.parametrize("address", ["10.0.0.5", "192.168.1.9", "fc00::1"])
def test_a_private_address_can_be_allowed_for_a_self_hosted_server(
    address: str, resolver: dict[str, list[str]]
) -> None:
    resolver[HOST] = [address]
    server = Server(page(observation("a")))

    assert read(server, allow_private_host=True).complete


@pytest.mark.parametrize(
    "address",
    [
        "169.254.169.254",
        "100.100.100.200",
        "192.0.0.192",
        "fd00:ec2::254",
        "fd00:ec2::254%eth0",
        "fd00:ec2::23",
        "fd20:ce::254",
        "fd00:c1::a9fe:a9fe",
        "::ffff:169.254.169.254",
        "0.0.0.0",
        "224.0.0.1",
        "127.0.0.1",
        "fec0::1",
    ],
)
def test_allowing_private_hosts_never_allows_metadata_or_loopback_names(
    address: str, resolver: dict[str, list[str]]
) -> None:
    resolver[HOST] = [address]
    server = Server(page())

    assert error_code(lambda: read(server, allow_private_host=True)) == "unsafe_host"
    assert server.requests == []


@pytest.mark.parametrize("base_url", ["https://10.0.0.5", "https://[fe80::1]"])
def test_a_non_public_address_literal_is_refused(base_url: str) -> None:
    server = Server(page())

    hosts = [httpx.URL(base_url).host]

    assert error_code(lambda: read(server, base_url, allowed_hosts=hosts)) == "unsafe_host"
    assert server.requests == []


def test_an_unresolvable_name_is_refused() -> None:
    server = Server(page())
    url, hosts = "https://no.such.test", ["no.such.test"]

    assert error_code(lambda: read(server, url, allowed_hosts=hosts)) == "unsafe_host"
    assert server.requests == []


def test_the_connection_goes_to_the_checked_address_under_the_original_name() -> None:
    server = Server(page(observation("a")))

    read(server)

    (request,) = server.requests
    assert request.url.host == PUBLIC_IP
    assert request.headers["host"] == HOST
    assert request.extensions["sni_hostname"] == HOST


def test_plain_http_to_this_machine_is_allowed() -> None:
    server = Server(page(observation("a")))

    assert read(server, base_url="http://localhost:3000").complete


def test_the_allowlist_is_a_required_argument() -> None:
    server = Server(page())

    with pytest.raises(TypeError, match="allowed_hosts"):
        read_observations(  # type: ignore[call-arg]
            BASE_URL,
            public_key=PUBLIC_KEY,
            secret_key=SECRET_KEY,
            trace_id=TRACE,
            transport=server.transport,
        )

    assert server.requests == []


@pytest.mark.parametrize(
    "allowed", [[], ["other.example.test"], ["example.test"], [f"{HOST}:443"], HOST]
)
def test_a_host_off_the_allowlist_is_not_looked_up_or_sent_a_key(
    allowed: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def looked_up(*args: Any, **kwargs: Any) -> list[Any]:
        raise AssertionError("an unlisted host was resolved")

    monkeypatch.setattr(socket, "getaddrinfo", looked_up)
    server = Server(page())

    assert error_code(lambda: read(server, allowed_hosts=allowed)) == "unsafe_host"
    assert server.requests == []


def test_this_machine_must_be_listed_too() -> None:
    server = Server(page())

    call = lambda: read(server, "http://localhost:3000", allowed_hosts=[HOST])  # noqa: E731

    assert error_code(call) == "unsafe_host"
    assert server.requests == []


def test_the_allowlist_ignores_case() -> None:
    server = Server(page(observation("a")))

    assert read(server, allowed_hosts={HOST.upper()}).complete


# ── into the generic importer ────────────────────────────────────────────────


def mapped(*items: dict[str, Any], **kwargs: Any) -> Any:
    return map_observations(read(Server(page(*items)), **kwargs), digest_key=DIGEST_KEY)


def test_observation_types_become_importer_records() -> None:
    result = mapped(
        observation("agent", "AGENT", name="planner"),
        observation(
            "gen",
            model="model-x",
            usageDetails={"input": 12, "output": 3, "total": 15},
            parentObservationId="agent",
        ),
        observation("tool", "TOOL", name="search", parentObservationId="agent"),
        observation("span", "SPAN", parentObservationId="agent"),
    )

    (model_call,) = result.model_calls
    assert model_call["gen_ai.operation.name"] == "chat"
    assert model_call["gen_ai.request.model"] == "model-x"
    assert model_call["gen_ai.usage.input_tokens"] == 12
    assert model_call["gen_ai.usage.output_tokens"] == 3
    assert model_call["duration_ms"] == 1500
    assert model_call["status"] == "success"
    assert [c["tool_name"] for c in result.tool_calls] == ["search"]
    assert result.agent == {"agent_name": "planner", "provider": None}
    assert result.spans_seen == 4
    assert result.skipped_spans == 1
    assert result.status_reasons == []
    # The reader is the named source; the reply states no server version.
    assert result.producers == ["novafabric-langfuse-import"]
    assert result.producer_support == "unidentified"


def test_nothing_is_invented_for_fields_the_source_did_not_send() -> None:
    result = mapped(observation("gen", name=None))

    (model_call,) = result.model_calls
    for key in (
        "gen_ai.request.model",
        "gen_ai.system",
        "gen_ai.usage.input_tokens",
        "gen_ai.usage.output_tokens",
    ):
        assert key not in model_call


@pytest.mark.parametrize(
    ("fields", "status", "reason"),
    [
        ({"level": "ERROR"}, "error", "span_error"),
        ({"level": None}, "partial", "span_status_unrecognised"),
        ({"level": "SOMETHING"}, "partial", "span_status_unrecognised"),
        ({"endTime": None}, "partial", "span_end_missing"),
        ({"endTime": "yesterday"}, "partial", "span_end_missing"),
        ({"parentObservationId": "not-in-this-read"}, "success", "parent_span_missing"),
    ],
)
def test_an_unknown_or_failed_outcome_is_never_a_successful_run(
    fields: dict[str, Any], status: str, reason: str
) -> None:
    result = mapped(observation("gen", **fields))

    assert result.model_calls[0]["status"] == status
    assert reason in result.status_reasons


def test_an_event_has_no_end_time_and_does_not_make_the_run_partial() -> None:
    result = mapped(observation("gen"), observation("event", "EVENT", endTime=None))

    assert result.status_reasons == []


def test_a_guardrail_observation_reports_no_verdict() -> None:
    result = mapped(observation("gen"), observation("guard", "GUARDRAIL"))

    assert [e["outcome"] for e in result.guardrail_events] == ["error"]
    assert "guardrail_outcome_unknown" in result.status_reasons


def test_an_incomplete_read_is_recorded_on_the_run() -> None:
    server = Server(page(observation("a"), cursor="c1"), page(observation("b")))
    partial = read(server, limits=ReadLimits(max_pages=1))

    result = map_observations(partial, digest_key=DIGEST_KEY)

    assert result.status_reasons == ["langfuse_page_limit"]


def test_a_read_with_no_observations_is_refused() -> None:
    empty = read(Server(page()))

    assert error_code(lambda: map_observations(empty)) == "no_observations"


def test_the_capsule_of_an_incomplete_read_is_partial_and_holds_no_content(
    tmp_path: Path,
) -> None:
    server = Server(
        page(
            observation("a", model="model-x", input=CANARY, output=CANARY, statusMessage=CANARY),
            cursor="c1",
        ),
        page(observation("b")),
    )
    partial = read(server, limits=ReadLimits(max_pages=1))

    capsule, finalized = write_ingest_capsule_finalized(
        map_observations(partial, digest_key=DIGEST_KEY), tmp_path
    )

    assert finalized.unsealed_reason is None
    read_back = read_capsule_manifest(capsule)
    assert read_back is not None
    manifest = read_back.data
    assert "finalization_error" not in manifest["metadata"]
    assert manifest["status"] == "partial"
    assert manifest["capture_mode"] == "otel-import"
    assert manifest["metadata"]["otlp.status_reasons"] == "langfuse_page_limit"
    for path in capsule.rglob("*"):
        if path.is_file():
            data = path.read_bytes()
            assert CANARY.encode() not in data, path.name
            assert SECRET_KEY.encode() not in data, path.name


def test_a_later_import_of_the_same_trace_leaves_the_sealed_capsule_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    init_local_identity(home)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))

    def imported(*items: dict[str, Any]) -> Path:
        result = map_observations(read(Server(page(*items))), digest_key=DIGEST_KEY)
        capsule, finalized = write_ingest_capsule_finalized(result, tmp_path / "runs")
        assert finalized.sealed, finalized.unsealed_reason
        return capsule

    def files(capsule: Path) -> dict[str, bytes]:
        return {str(p): p.read_bytes() for p in sorted(capsule.rglob("*")) if p.is_file()}

    first = imported(observation("a", model="model-x"))
    before = files(first)
    # The same trace again, once identical and once after a late observation arrived.
    repeat = imported(observation("a", model="model-x"))
    late = imported(observation("a", model="model-x"), observation("b", model="model-x"))

    assert len({first, repeat, late}) == 3
    assert files(first) == before
