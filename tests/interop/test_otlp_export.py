"""Opt-in OTLP/HTTP export of a capsule, tested against a local fake receiver only."""

from __future__ import annotations

import base64
import errno
import json
import socket
import ssl
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.interop.otlp_export import (
    OtlpExportError,
    build_trace_request,
    export_capsule,
)
from novafabric.otel.genai_ingest import ingest_otlp_json, write_ingest_capsule_finalized

PROMPT = "PROMPT-TEXT-MUST-STAY-LOCAL"
REPLY = "REPLY-TEXT-MUST-STAY-LOCAL"
ARGUMENT = "TOOL-ARGUMENT-MUST-STAY-LOCAL"
RESULT = "TOOL-RESULT-MUST-STAY-LOCAL"
CONTENT = (PROMPT, REPLY, ARGUMENT, RESULT)


def _capsule(tmp_path: Path, *, model: Any = "model-a", tool: str = "search") -> Path:
    directory = tmp_path / "capsule"
    directory.mkdir()
    (directory / "capsule.yaml").write_text(
        yaml.safe_dump(
            {
                "run_id": "01HZY0000000000000000000AA",
                "status": "failure",
                "provider": "openai",
                "agent_name": "planner",
                "created_at": "2026-07-04T00:00:00Z",
                "finished_at": "2026-07-04T00:00:02Z",
            }
        ),
        encoding="utf-8",
    )
    model_call = {
        "gen_ai.system": "openai",
        "gen_ai.request.model": model,
        "gen_ai.usage.input_tokens": 11,
        "gen_ai.usage.output_tokens": 7,
        "gen_ai.response.finish_reasons": ["stop"],
        "gen_ai.request.messages": [{"role": "user", "content": PROMPT}],
        "gen_ai.response.choices": [{"message": {"content": REPLY}}],
        "started_at": "2026-07-04T00:00:00Z",
        "finished_at": "2026-07-04T00:00:01Z",
    }
    tool_call = {
        "tool_name": tool,
        "arguments": {"q": ARGUMENT},
        "result": RESULT,
        "status": "error",
    }
    (directory / "model-calls.jsonl").write_text(json.dumps(model_call) + "\n", encoding="utf-8")
    (directory / "tool-calls.jsonl").write_text(json.dumps(tool_call) + "\n", encoding="utf-8")
    return directory


def _state(directory: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in directory.iterdir()}


@dataclass
class Receiver:
    """A fake OTLP/HTTP endpoint: records each request and sends a canned reply."""

    url: str = ""
    status: int = 200
    body: bytes = b"{}"
    reply_headers: dict[str, str] = field(default_factory=dict)
    requests: list[tuple[str, dict[str, str], bytes]] = field(default_factory=list)


@pytest.fixture
def receiver() -> Iterator[Receiver]:
    state = Receiver()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 -- http.server's name
            length = int(self.headers.get("content-length", "0"))
            headers = {k.lower(): v for k, v in self.headers.items()}
            state.requests.append((self.path, headers, self.rfile.read(length)))
            self.send_response(state.status)
            for key, value in state.reply_headers.items():
                self.send_header(key, value)
            self.send_header("content-length", str(len(state.body)))
            self.end_headers()
            self.wfile.write(state.body)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    state.url = f"http://127.0.0.1:{server.server_address[1]}/api/public/otel/v1/traces"
    yield state
    server.shutdown()
    server.server_close()


def _spans(request: dict[str, Any]) -> list[dict[str, Any]]:
    return request["resourceSpans"][0]["scopeSpans"][0]["spans"]


def _attributes(span: dict[str, Any]) -> dict[str, Any]:
    return {item["key"]: item["value"] for item in span["attributes"]}


def test_sends_one_trace_request_with_the_callers_headers(
    tmp_path: Path, receiver: Receiver
) -> None:
    capsule = _capsule(tmp_path)

    result = export_capsule(
        capsule, receiver.url, headers={"Authorization": "Bearer fake", "x-extra": "1"}
    )

    assert result.status == "accepted"
    assert result.http_status == 200
    assert result.spans_sent == 3
    assert result.seal_status == "absent"
    assert result.capsule_run_id == "01HZY0000000000000000000AA"
    ((path, headers, body),) = receiver.requests
    assert path == "/api/public/otel/v1/traces"
    assert headers["content-type"] == "application/json"
    assert headers["authorization"] == "Bearer fake"
    assert headers["x-extra"] == "1"
    assert json.loads(body) == build_trace_request(capsule)


def test_the_request_is_an_otlp_export_trace_service_request(tmp_path: Path) -> None:
    pytest.importorskip("opentelemetry.proto")
    from google.protobuf import json_format
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
        ExportTraceServiceRequest,
    )

    request = build_trace_request(_capsule(tmp_path))
    # OTLP/JSON writes ids as hex; protobuf's JSON mapping wants base64 for bytes.
    for span in _spans(request):
        for key in ("traceId", "spanId", "parentSpanId"):
            if key in span:
                span[key] = base64.b64encode(bytes.fromhex(span[key])).decode()

    parsed = json_format.ParseDict(request, ExportTraceServiceRequest())

    root, chat, tool = parsed.resource_spans[0].scope_spans[0].spans
    assert (len(root.trace_id), len(root.span_id)) == (16, 8)
    assert chat.parent_span_id == tool.parent_span_id == root.span_id
    assert (root.kind, chat.kind, tool.kind) == (1, 3, 1)
    assert (root.status.code, chat.status.code, tool.status.code) == (2, 0, 2)
    assert (chat.end_time_unix_nano - chat.start_time_unix_nano) == 1_000_000_000
    assert tool.start_time_unix_nano == 0  # not recorded, so not invented
    service = parsed.resource_spans[0].resource.attributes[0]
    assert (service.key, service.value.string_value) == ("service.name", "novafabric")


def test_metadata_is_mapped_with_otlp_value_types(tmp_path: Path) -> None:
    root, chat, tool = _spans(build_trace_request(_capsule(tmp_path)))

    assert (root["name"], chat["name"], tool["name"]) == (
        "invoke_agent planner",
        "chat model-a",
        "execute_tool search",
    )
    attributes = _attributes(chat)
    assert attributes["gen_ai.request.model"] == {"stringValue": "model-a"}
    assert attributes["gen_ai.usage.input_tokens"] == {"intValue": "11"}
    assert attributes["gen_ai.response.finish_reasons"] == {
        "arrayValue": {"values": [{"stringValue": "stop"}]}
    }


@pytest.mark.parametrize("level", ["standard", "forensic"])
def test_no_content_leaves_at_any_capture_level(
    tmp_path: Path, receiver: Receiver, monkeypatch: pytest.MonkeyPatch, level: str
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)

    export_capsule(_capsule(tmp_path), receiver.url)

    ((_, _, body),) = receiver.requests
    for text in CONTENT:
        assert text.encode() not in body


def test_every_span_of_an_imported_capsule_says_it_was_imported(tmp_path: Path) -> None:
    native = build_trace_request(_capsule(tmp_path))
    assert "novafabric.capture_mode" not in json.dumps(native)

    imported, _ = write_ingest_capsule_finalized(ingest_otlp_json(native), tmp_path / "in")
    spans = _spans(build_trace_request(imported))

    assert len(spans) == 3
    for span in spans:
        assert _attributes(span)["novafabric.capture_mode"] == {"stringValue": "otel-import"}


def test_the_import_mark_is_known_when_it_comes_back(tmp_path: Path) -> None:
    first, _ = write_ingest_capsule_finalized(
        ingest_otlp_json(build_trace_request(_capsule(tmp_path))), tmp_path / "one"
    )

    result = ingest_otlp_json(build_trace_request(first))

    assert "novafabric.capture_mode" not in json.dumps([result.model_calls, result.tool_calls])
    assert "novafabric.capture_mode" not in result.dropped_keys


@pytest.mark.parametrize("mode", ["manual", "cli-wrapper", "sdk-decorator"])
def test_only_a_capsule_novafabric_did_not_capture_is_marked(tmp_path: Path, mode: str) -> None:
    capsule = _capsule(tmp_path)
    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    (capsule / "capsule.yaml").write_text(yaml.safe_dump({**manifest, "capture_mode": mode}))

    marks = [_attributes(span).get("novafabric.capture_mode")
             for span in _spans(build_trace_request(capsule))]

    assert marks == [{"stringValue": "manual"} if mode == "manual" else None] * 3


def test_content_in_a_metadata_field_of_the_wrong_type_is_dropped(tmp_path: Path) -> None:
    request = build_trace_request(_capsule(tmp_path, model={"nested": PROMPT}))

    assert PROMPT not in json.dumps(request)
    assert "gen_ai.request.model" not in _attributes(_spans(request)[1])


def test_names_are_redacted_and_bounded(tmp_path: Path) -> None:
    token = "ghp_" + "a1B2" * 9
    request = build_trace_request(_capsule(tmp_path, model="m" * 1000, tool=f"run {token}"))

    assert token not in json.dumps(request)
    _, chat, _ = _spans(request)
    assert len(_attributes(chat)["gen_ai.request.model"]["stringValue"]) == 256


def test_the_capsule_is_not_modified(tmp_path: Path, receiver: Receiver) -> None:
    capsule = _capsule(tmp_path)
    before = _state(capsule)

    export_capsule(capsule, receiver.url)

    assert _state(capsule) == before


def test_a_capsule_with_a_broken_seal_is_not_exported(
    tmp_path: Path, receiver: Receiver
) -> None:
    capsule = _capsule(tmp_path)
    (capsule / ".seal").write_text("not a seal", encoding="utf-8")

    with pytest.raises(OtlpExportError, match="seal does not verify or does not cover"):
        export_capsule(capsule, receiver.url)

    assert receiver.requests == []


def test_a_directory_that_is_not_a_capsule_is_refused(
    tmp_path: Path, receiver: Receiver
) -> None:
    with pytest.raises(OtlpExportError, match="not a capsule"):
        export_capsule(tmp_path, receiver.url)

    assert receiver.requests == []


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://collector.example.com/v1/traces",  # cleartext off this machine
        "https://user:pass@collector.example.com/v1/traces",
        "https://collector.example.com/v1/traces?token=abc",
        "https://collector.example.com/v1/traces#frag",
        "ftp://127.0.0.1/v1/traces",
        "https:///v1/traces",
        "http://127.0.0.1:notaport/v1/traces",
    ],
)
def test_an_unsafe_endpoint_is_refused_before_anything_is_sent(
    tmp_path: Path, endpoint: str
) -> None:
    with pytest.raises(OtlpExportError, match="endpoint"):
        export_capsule(_capsule(tmp_path), endpoint)


def test_a_header_that_cannot_be_sent_is_refused_without_echoing_it(
    tmp_path: Path, receiver: Receiver
) -> None:
    with pytest.raises(OtlpExportError) as caught:
        export_capsule(
            _capsule(tmp_path), receiver.url, headers={"Authorization": "secret\r\nvalue"}
        )

    assert "secret" not in str(caught.value)
    assert receiver.requests == []


def test_a_redirect_is_not_followed(tmp_path: Path, receiver: Receiver) -> None:
    receiver.status = 307
    receiver.reply_headers = {"location": receiver.url + "/elsewhere"}

    result = export_capsule(_capsule(tmp_path), receiver.url)

    assert result.status == "rejected"
    assert len(receiver.requests) == 1


def test_proxy_variables_are_not_used(
    tmp_path: Path, receiver: Receiver, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)

    assert export_capsule(_capsule(tmp_path), receiver.url).status == "accepted"


@pytest.mark.parametrize(
    ("status", "outcome"),
    [
        (401, "rejected"),
        (500, "rejected"),
        (429, "retryable"),
        (502, "retryable"),
        (503, "retryable"),
        (504, "retryable"),
    ],
)
def test_http_failures_are_reported_and_sent_only_once(
    tmp_path: Path, receiver: Receiver, status: int, outcome: str
) -> None:
    receiver.status = status

    result = export_capsule(_capsule(tmp_path), receiver.url)

    assert (result.status, result.http_status) == (outcome, status)
    assert len(receiver.requests) == 1


def test_a_partial_success_reports_the_rejected_span_count(
    tmp_path: Path, receiver: Receiver
) -> None:
    receiver.body = json.dumps(
        {"partialSuccess": {"rejectedSpans": "2", "errorMessage": "bad"}}
    ).encode()

    result = export_capsule(_capsule(tmp_path), receiver.url)

    assert (result.status, result.rejected_spans) == ("partial", 2)


@pytest.mark.parametrize(
    "body",
    [
        b"<html>sign in</html>",
        b"",
        b"[]",
        b'{"partialSuccess":{"rejectedSpans":"x"}}',
        b'{"partialSuccess":{"rejectedSpans":Infinity}}',
    ],
)
def test_a_200_that_is_not_an_otlp_reply_is_not_called_accepted(
    tmp_path: Path, receiver: Receiver, body: bytes
) -> None:
    receiver.body = body

    assert export_capsule(_capsule(tmp_path), receiver.url).status == "unconfirmed"


def test_an_oversized_reply_is_not_read_in_full(tmp_path: Path, receiver: Receiver) -> None:
    receiver.body = b'{"padding":"' + b"x" * 200_000 + b'"}'

    assert export_capsule(_capsule(tmp_path), receiver.url).status == "unconfirmed"


def test_an_unreachable_endpoint_is_reported_not_raised(tmp_path: Path) -> None:
    result = export_capsule(_capsule(tmp_path), "http://127.0.0.1:1/v1/traces", timeout_s=2)

    assert (result.status, result.http_status) == ("unreachable", None)


@pytest.mark.parametrize("missing", ["thread", "handle"])
def test_without_a_time_limit_nothing_is_sent_and_it_is_reported(
    tmp_path: Path, receiver: Receiver, monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    """The computer is out of threads, or out of file handles once it has connected."""
    capsule = _capsule(tmp_path)

    if missing == "thread":
        def no_thread(self: threading.Thread) -> None:
            raise RuntimeError("can't start new thread")

        monkeypatch.setattr(threading.Timer, "start", no_thread)
    else:
        def no_handle(self: socket.socket) -> socket.socket:
            raise OSError(errno.EMFILE, "Too many open files")

        monkeypatch.setattr(socket.socket, "dup", no_handle)
    result = export_capsule(capsule, receiver.url)

    assert (result.status, result.http_status) == ("unreachable", None)
    assert receiver.requests == []


def test_without_a_handle_for_the_certificates_it_is_reported_not_raised(
    tmp_path: Path, receiver: Receiver, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The HTTP library reads its CA file before it connects."""
    capsule = _capsule(tmp_path)

    def no_handle(*_: Any, **__: Any) -> None:
        raise OSError(errno.EMFILE, "Too many open files")

    monkeypatch.setattr(ssl.SSLContext, "load_verify_locations", no_handle)
    result = export_capsule(capsule, receiver.url)

    assert (result.status, result.http_status) == ("unreachable", None)
    assert receiver.requests == []


def test_too_many_spans_are_refused_before_sending(
    tmp_path: Path, receiver: Receiver, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("novafabric.interop.otlp_export.MAX_SPANS", 2)

    with pytest.raises(OtlpExportError, match="spans"):
        export_capsule(_capsule(tmp_path), receiver.url)

    assert receiver.requests == []


def test_a_request_over_the_size_limit_is_refused_before_sending(
    tmp_path: Path, receiver: Receiver, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("novafabric.interop.otlp_export.MAX_REQUEST_BYTES", 100)

    with pytest.raises(OtlpExportError, match="bytes"):
        export_capsule(_capsule(tmp_path), receiver.url)

    assert receiver.requests == []


@pytest.mark.parametrize("value", ["Bearer fake-key ", " Bearer fake-key", "Bearer fake-key\t"])
def test_a_header_value_with_outer_whitespace_is_refused_not_reported_as_sent(
    tmp_path: Path, receiver: Receiver, value: str
) -> None:
    """The HTTP library will not send it, so "unconfirmed" would claim it might have arrived."""
    with pytest.raises(OtlpExportError, match="Authorization") as caught:
        export_capsule(_capsule(tmp_path), receiver.url, headers={"Authorization": value})

    assert "fake-key" not in str(caught.value)
    assert receiver.requests == []


def test_a_reply_sent_a_few_bytes_at_a_time_does_not_outlast_the_timeout(tmp_path: Path) -> None:
    """Each read is quicker than the timeout; only a limit on the whole body ends it."""

    class Drip(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 -- http.server's name
            self.rfile.read(int(self.headers.get("content-length", "0")))
            self.send_response(200)
            self.send_header("content-length", "1000")
            self.end_headers()
            try:
                for _ in range(10):
                    self.wfile.write(b" ")
                    time.sleep(0.5)
            except OSError:
                pass  # the exporter gave up, as it should

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Drip)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/v1/traces"
        started = time.monotonic()
        result = export_capsule(_capsule(tmp_path), url, timeout_s=1.0)
        elapsed = time.monotonic() - started
    finally:
        server.shutdown()
        server.server_close()

    assert (result.status, result.http_status) == ("unconfirmed", 200)
    assert elapsed < 3.0  # the whole body would take 5 s
