"""The Probo evidence upload, against a local stub.

The stub's reply is written from Probo's source at ``PROBO_SOURCE_RELEASE``; it is not
a recording of a Probo server.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from email.parser import BytesParser
from email.policy import HTTP
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from novafabric.interop.grc_export import GrcVerificationRecord
from novafabric.interop.grc_probo import (
    GRAPHQL_PATH,
    ProboUploadError,
    ProboUploadResult,
    upload_to_probo,
)

TOKEN = "probo-" + "test-token-value"
CONTROL = "aW50ZXJuYWwtY29udHJvbA"
ACCEPTED = {
    "data": {
        "uploadInternalControlEvidence": {
            "evidenceEdge": {"node": {"id": "ZXZpZGVuY2U", "state": "FULFILLED", "type": "FILE"}}
        }
    }
}
DENIED = {"data": None, "errors": [{"message": "no", "extensions": {"code": "FORBIDDEN"}}]}


@dataclass
class Stub:
    status: int = 200
    body: bytes = json.dumps(ACCEPTED).encode()
    location: str | None = None
    requests: list[tuple[str, dict[str, str], bytes]] = field(default_factory=list)
    url: str = ""


@pytest.fixture()
def stub() -> Iterator[Stub]:
    state = Stub()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 -- the base class names it
            length = int(self.headers.get("content-length", "0"))
            headers = {k.lower(): v for k, v in self.headers.items()}
            state.requests.append((self.path, headers, self.rfile.read(length)))
            self.send_response(state.status)
            if state.location:
                self.send_header("Location", state.location)
            self.send_header("Content-Length", str(len(state.body)))
            self.end_headers()
            self.wfile.write(state.body)

        def log_message(self, *args: object) -> None:
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    state.url = f"http://127.0.0.1:{server.server_address[1]}"
    yield state
    server.shutdown()
    server.server_close()
    thread.join(5)


def _record(status: str = "passed") -> GrcVerificationRecord:
    return GrcVerificationRecord(
        evaluated_at="2026-12-31T00:00:00+00:00", bundle_file="b.zip", status=status
    )


def _upload(stub: Stub, tmp_path: Path, **kwargs: object) -> ProboUploadResult:
    arguments: dict[str, object] = {
        "internal_control_id": CONTROL,
        "token": TOKEN,
        "allowed_hosts": ["127.0.0.1"],
        "receipt_dir": tmp_path,
        "timeout_s": 5.0,
    }
    arguments.update(kwargs)
    origin = str(arguments.pop("origin", stub.url))
    records = arguments.pop("records", [_record()])
    return upload_to_probo(records, origin, **arguments)  # type: ignore[arg-type]


def _parts(headers: dict[str, str], body: bytes) -> list[tuple[str, str, bytes]]:
    head = f"content-type: {headers['content-type']}\r\n\r\n".encode()
    message = BytesParser(policy=HTTP).parsebytes(head + body)
    return [
        (
            str(part.get_param("name", header="content-disposition")),
            part.get_content_type(),
            part.get_payload(decode=True),  # type: ignore[misc]
        )
        for part in message.iter_parts()  # type: ignore[attr-defined]
    ]


def test_the_request_follows_the_graphql_multipart_shape(stub: Stub, tmp_path: Path) -> None:
    result = _upload(stub, tmp_path, records=[_record("failed")])

    assert (result.status, result.evidence_id) == ("accepted", "ZXZpZGVuY2U")
    [(path, headers, body)] = stub.requests
    assert path == GRAPHQL_PATH
    assert headers["authorization"] == f"Bearer {TOKEN}"
    operations, mapping, upload = _parts(headers, body)
    assert [operations[0], mapping[0], upload[0]] == ["operations", "map", "0"]
    sent = json.loads(operations[2])
    assert sent["variables"] == {"input": {"internalControlId": CONTROL, "file": None}}
    assert "uploadInternalControlEvidence" in sent["query"]
    assert json.loads(mapping[2]) == {"0": ["variables.input.file"]}
    assert upload[1] == "application/json"
    assert json.loads(upload[2])["records"][0]["status"] == "failed"


def test_the_token_is_in_no_file_and_not_in_the_result(stub: Stub, tmp_path: Path) -> None:
    result = _upload(stub, tmp_path)

    receipt = json.loads(result.receipt_path.read_text(encoding="utf-8"))
    assert receipt["outcome"] == "accepted"
    assert receipt["record_statuses"] == {"passed": 1}
    for path in tmp_path.iterdir():
        assert TOKEN not in path.read_text(encoding="utf-8")
    assert TOKEN not in repr(result)


@pytest.mark.parametrize(
    ("status", "body", "expected", "code"),
    [
        (401, b"", "rejected", None),
        (500, b"", "unconfirmed", None),
        (503, b"", "unconfirmed", None),
        (200, b"not json", "unconfirmed", None),
        (200, b'{"data": {}}', "unconfirmed", None),
        (200, json.dumps(DENIED).encode(), "rejected", "FORBIDDEN"),
        # An error that says nothing about whether the item was stored.
        (200, b'{"errors": [{"extensions": {"code": "INTERNAL_SERVER_ERROR"}}]}',
         "unconfirmed", "INTERNAL_SERVER_ERROR"),
        (200, b'{"errors": [{"message": "no code"}]}', "unconfirmed", None),
    ],
    ids=[
        "401", "500", "503", "not-json", "no-id",
        "graphql-refused", "graphql-internal", "graphql-no-code",
    ],
)
def test_a_failure_is_never_success_and_is_sent_once(
    stub: Stub, tmp_path: Path, status: int, body: bytes, expected: str, code: str | None
) -> None:
    stub.status, stub.body = status, body
    result = _upload(stub, tmp_path)
    assert (result.status, result.evidence_id, result.error_code) == (expected, None, code)
    assert len(stub.requests) == 1


def test_a_redirect_is_not_followed(stub: Stub, tmp_path: Path) -> None:
    stub.status, stub.location = 307, f"{stub.url}/elsewhere"
    assert _upload(stub, tmp_path).status == "rejected"
    assert [path for path, _, _ in stub.requests] == [GRAPHQL_PATH]


def test_no_server_is_unreachable(stub: Stub, tmp_path: Path) -> None:
    result = _upload(stub, tmp_path, origin="http://127.0.0.1:1")
    assert (result.status, result.http_status) == ("unreachable", None)
    assert stub.requests == []


@pytest.mark.parametrize(
    "kwargs",
    [
        {"origin": "http://probo.example", "allowed_hosts": ["probo.example"]},
        {"origin": "https://probo.example", "allowed_hosts": ["other.example"]},
        {"origin": "https://user:pw@probo.example", "allowed_hosts": ["probo.example"]},
        {"allowed_hosts": "127.0.0.1"},
        {"token": ""},
        {"token": "two words"},
        {"internal_control_id": "a b"},
        {"records": []},
        {"timeout_s": float("inf")},
    ],
    ids=["clear-text", "host", "userinfo", "bare-string", "no-token", "token-space",
         "control-id", "no-records", "timeout"],
)
def test_unsafe_input_is_refused_before_anything_is_sent(
    stub: Stub, tmp_path: Path, kwargs: dict[str, object]
) -> None:
    with pytest.raises(ProboUploadError) as refused:
        _upload(stub, tmp_path, **kwargs)
    assert TOKEN not in str(refused.value)
    assert stub.requests == []
    assert list(tmp_path.iterdir()) == []


def test_a_receipt_directory_inside_a_capsule_is_refused(stub: Stub, tmp_path: Path) -> None:
    (tmp_path / "capsule.yaml").write_text("run_id: r\n", encoding="utf-8")
    with pytest.raises(ProboUploadError):
        _upload(stub, tmp_path)
    assert stub.requests == []
