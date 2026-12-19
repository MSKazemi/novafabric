"""The two request-size settings of ``nova server``, and its limits over a real socket.

``server.max_body_bytes`` covers ordinary routes and
``server.ingest.max_upload_bytes`` covers ``POST /v0/capsules``. The socket
tests run uvicorn on 127.0.0.1, because what a server does with a request it has
not finished receiving cannot be seen from inside the process.
"""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import socket
import threading
import time
import zipfile
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
import yaml

pytest.importorskip("fastapi")
uvicorn = pytest.importorskip("uvicorn")

from asgi_probe import send_request  # noqa: E402
from fastapi.routing import iter_route_contexts  # noqa: E402

from novafabric.client import NovaFabricClient  # noqa: E402
from novafabric.serve.app import create_app as create_serve_app  # noqa: E402
from novafabric.server import deps  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.config import ServerConfig, load_config  # noqa: E402

TOKEN = "local-token-" + "a" * 32
KIB = 1024
MIB = 1024 * KIB
ORDINARY_DEFAULT = 16 * MIB
UPLOAD_DEFAULT = 256 * MIB
FRAMING = MIB  # what an upload of unknown length is allowed beyond its cap
AUTH = [("Authorization", f"Bearer {TOKEN}")]
JSON = [("Content-Type", "application/json")]
MULTIPART = [("Content-Type", "multipart/form-data; boundary=BB")]
CHUNKED = [("Transfer-Encoding", "chunked")]
BULK = "/v0/capsules/bulk-delete"
GOLDEN = Path(__file__).parents[1] / "fixtures/golden-capsule/v0.109.0-evidence-lab/corrected"
PUBLIC_WRITES = {
    "/v0/auth/device/code",
    "/v0/auth/token",
    "/v0/auth/approve",
    "/v0/auth/saml/acs",
    # The dashboard's sign-in exchange: its credential is the body, which is held to
    # ``SESSION_BODY_LIMIT`` (tests/serve/test_browser_session.py).
    "/api/session",
}


def _server_app(tmp_path: Path, config: ServerConfig | None = None, **settings: Any) -> Any:
    cfg = config or ServerConfig.model_validate(
        {"db_path": str(tmp_path / "server.db"), **settings}
    )
    cfg.local_token = TOKEN
    app = create_app(cfg)
    (tmp_path / "runs").mkdir(exist_ok=True)
    app.dependency_overrides[deps.get_capsule_dir] = lambda: tmp_path / "runs"
    return app


class _Watched:
    """Passes requests through and says when the app has been handed body bytes."""

    def __init__(self, app: Any) -> None:
        self.app = app
        self.read = threading.Event()

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        async def watched() -> Any:
            message = await receive()
            if message["type"] == "http.request" and message.get("body"):
                self.read.set()
            return message

        await self.app(scope, watched if scope["type"] == "http" else receive, send)


@contextmanager
def _serving(app: Any) -> Iterator[int]:
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, log_level="critical"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 30
        while not server.started:
            assert thread.is_alive() and time.monotonic() < deadline, "server did not start"
            time.sleep(0.01)
        yield listener.getsockname()[1]
    finally:
        server.should_exit = True
        thread.join(20)
        listener.close()
    # Shutdown waits for requests in hand, so what follows sees what they did.
    assert not thread.is_alive(), "server did not finish its requests"


def _exchange(
    port: int,
    method: str,
    path: str,
    headers: list[tuple[str, str]],
    body: bytes = b"",
    *,
    half_close: bool = False,
    close_once: threading.Event | None = None,
) -> tuple[int, bytes]:
    """Send exactly *body* and read one answer; status 0 if the server sends none.

    Nothing completes the request for the caller: a server that waits for more
    than it was sent answers nothing, and the socket times out.
    """
    head = [f"{method} {path} HTTP/1.1", "Host: 127.0.0.1", "Connection: close"]
    head += [f"{name}: {value}" for name, value in headers]
    with socket.create_connection(("127.0.0.1", port), timeout=20) as conn:
        conn.sendall(("\r\n".join(head) + "\r\n\r\n").encode("latin-1") + body)
        if close_once is not None:
            # Closing at once would make the server drop even a whole request.
            assert close_once.wait(20), "the server never read the body"
        if half_close or close_once is not None:
            conn.shutdown(socket.SHUT_WR)
        data = b""
        while b"\r\n\r\n" not in data:
            more = conn.recv(65536)
            if not more:
                return 0, b""
            data += more
        top, _, answer = data.partition(b"\r\n\r\n")
        length = re.search(rb"(?i)\r\ncontent-length: (\d+)", top)
        while length and len(answer) < int(length.group(1)):
            more = conn.recv(65536)
            if not more:
                break
            answer += more
    return int(top.split()[1]), answer


def _chunked(data: bytes, *, end: bool) -> bytes:
    pieces = [data[i : i + 64 * KIB] for i in range(0, len(data), 64 * KIB)]
    framed = b"".join(b"%x\r\n%s\r\n" % (len(p), p) for p in pieces)
    return framed + (b"0\r\n\r\n" if end else b"")


def _length(n: int) -> list[tuple[str, str]]:
    return [("Content-Length", str(n))]


def _capsule_zip(run_id: str, padding: int = 0) -> bytes:
    manifest = {
        "run_id": run_id,
        "schema_version": "0.4.0",
        "status": "success",
        "created_at": "2026-01-01T00:00:00Z",
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("capsule.yaml", yaml.safe_dump(manifest))
        if padding:
            zf.writestr("pad.bin", os.urandom(padding))
    return buf.getvalue()


def _form(data: bytes) -> bytes:
    return (
        b'--BB\r\nContent-Disposition: form-data; name="capsule"; filename="c.zip"\r\n'
        b"Content-Type: application/zip\r\n\r\n" + data + b"\r\n--BB--\r\n"
    )


def _stored(tmp_path: Path) -> list[str]:
    """Everything under the capsule directory, temporary files included."""
    runs = tmp_path / "runs"
    staging = runs / ".ingest-tmp"
    return sorted(
        [p.name for p in runs.iterdir() if p != staging]
        + [f".ingest-tmp/{p.name}" for p in (staging.iterdir() if staging.exists() else [])]
    )


# ---------- the two settings ----------


def _from_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, value: int) -> Any:
    env = {
        "max_body_bytes": "NOVAFABRIC_SERVER_MAX_BODY_BYTES",
        "max_upload_bytes": "NOVAFABRIC_SERVER_INGEST_MAX_UPLOAD_BYTES",
    }[name]
    monkeypatch.setenv(env, str(value))
    return ServerConfig(db_path=str(tmp_path / "server.db"))


def _from_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, value: int) -> Any:
    document: dict[str, Any] = {"db_path": str(tmp_path / "server.db")}
    if name == "max_body_bytes":
        document[name] = value
    else:
        document["ingest"] = {name: value}
    path = tmp_path / "server.yaml"
    path.write_text(yaml.safe_dump(document))
    return load_config(path, strict=True)


@pytest.mark.parametrize("source", [_from_env, _from_file], ids=["env", "file"])
@pytest.mark.parametrize(
    ("name", "value", "ordinary", "upload"),
    [
        ("max_body_bytes", 4 * KIB, 4 * KIB, UPLOAD_DEFAULT),
        ("max_body_bytes", 512 * MIB, 512 * MIB, UPLOAD_DEFAULT),
        ("max_upload_bytes", 4 * KIB, ORDINARY_DEFAULT, 4 * KIB),
        ("max_upload_bytes", 512 * MIB, ORDINARY_DEFAULT, 512 * MIB),
        ("max_upload_bytes", 0, ORDINARY_DEFAULT, 0),
    ],
    ids=["body-below", "body-above", "upload-below", "upload-above", "upload-off"],
)
def test_each_setting_changes_only_its_own_routes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    source: Any,
    name: str,
    value: int,
    ordinary: int,
    upload: int,
) -> None:
    app = _server_app(tmp_path, source(tmp_path, monkeypatch, name, value))
    admin = {"authorization": f"Bearer {TOKEN}"}

    def answer(path: str, content_type: str, declared: int) -> tuple[int, bytes]:
        headers = {**admin, "content-type": content_type}
        body = b'{"run_ids": [], "dry_run": true}' if path == BULK else _form(b"x")
        got = send_request(app, "POST", path, chunks=[body], headers=headers, declared=declared)
        return got.status, got.body

    json_type = "application/json"
    form_type = "multipart/form-data; boundary=BB"
    assert answer(BULK, json_type, ordinary)[0] != 413
    status, body = answer(BULK, json_type, ordinary + 1)
    assert status == 413
    assert json.loads(body)["error"]["details"]["limit_bytes"] == ordinary

    if upload:
        assert answer("/v0/capsules", form_type, upload)[0] != 413
        status, body = answer("/v0/capsules", form_type, upload + 1)
        assert status == 413
        assert json.loads(body)["error"]["details"]["limit_bytes"] == upload
    else:
        assert answer("/v0/capsules", form_type, 4096 * MIB)[0] != 413


def test_the_environment_wins_over_the_config_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "server.yaml"
    path.write_text(yaml.safe_dump({"max_body_bytes": 111, "ingest": {"max_upload_bytes": 222}}))
    monkeypatch.setenv("NOVAFABRIC_SERVER_MAX_BODY_BYTES", "333")
    monkeypatch.setenv("NOVAFABRIC_SERVER_INGEST_MAX_UPLOAD_BYTES", "444")

    config = load_config(path, strict=True)

    assert (config.max_body_bytes, config.ingest.max_upload_bytes) == (333, 444)


def test_the_defaults_are_16_and_256_mib() -> None:
    config = ServerConfig()
    assert config.max_body_bytes == 16_777_216 == ORDINARY_DEFAULT
    assert config.ingest.max_upload_bytes == UPLOAD_DEFAULT


def test_a_real_client_uploads_a_capsule_between_the_two_defaults(tmp_path: Path) -> None:
    capsule = tmp_path / "01JREQUESTLIMITS000000000A"
    shutil.copytree(GOLDEN, capsule, ignore=shutil.ignore_patterns(".seal"))
    (capsule / "outputs").mkdir(exist_ok=True)
    (capsule / "outputs" / "model.bin").write_bytes(os.urandom(24 * MIB))
    app = _server_app(tmp_path)

    with _serving(app) as port:
        with NovaFabricClient(f"http://127.0.0.1:{port}/v0", token=TOKEN) as client:
            summary = client.upload_capsule(capsule).data
        refused, _ = _exchange(
            port, "POST", BULK, AUTH + JSON + _length(ORDINARY_DEFAULT + 1)
        )

    stored = tmp_path / "runs" / summary.run_id / "outputs" / "model.bin"
    assert stored.read_bytes() == (capsule / "outputs" / "model.bin").read_bytes()
    assert refused == 413


# ---------- credential first; bounded while it streams ----------


@pytest.mark.parametrize("framing", [_length(1000), CHUNKED], ids=["declared", "chunked"])
@pytest.mark.parametrize("app_name", ["server", "serve"])
def test_a_protected_route_checks_the_credential_first(
    tmp_path: Path, app_name: str, framing: list[tuple[str, str]]
) -> None:
    if app_name == "server":
        app = _server_app(tmp_path)
    else:
        app = create_serve_app(token="s" * 43, capsule_dir=tmp_path, db_path=tmp_path / "r.db")
    routes = [
        (method, re.sub(r"\{[^}]+\}", "x", context.path))
        for context in iter_route_contexts(app.routes)
        for method in sorted((context.methods or set()) - {"GET", "HEAD", "OPTIONS"})
        if context.path not in PUBLIC_WRITES and not context.path.startswith("/scim/")
    ]
    assert len(routes) > 25

    with _serving(app) as port:
        for method, path in routes:
            status, _ = _exchange(port, method, path, JSON + framing)
            assert status == 401, f"{method} {path}"


@pytest.mark.parametrize(
    ("path", "content_type", "sent", "cap"),
    [
        (BULK, JSON, 64 * KIB + 1, 64 * KIB),
        ("/v0/assets", JSON, 64 * KIB + 1, 64 * KIB),
        ("/v0/capsules", MULTIPART, 128 * KIB + FRAMING + 1, 128 * KIB),
    ],
    ids=["bulk-delete", "assets", "upload"],
)
def test_an_unfinished_chunked_body_is_refused_once_it_passes_the_cap(
    tmp_path: Path, path: str, content_type: list[tuple[str, str]], sent: int, cap: int
) -> None:
    app = _server_app(tmp_path, max_body_bytes=64 * KIB, ingest={"max_upload_bytes": 128 * KIB})
    body = _form(b"a" * sent)[:sent] if path == "/v0/capsules" else b"a" * sent

    with _serving(app) as port:
        status, answer = _exchange(
            port, "POST", path, AUTH + content_type + CHUNKED, _chunked(body, end=False)
        )

    assert status == 413, answer
    assert json.loads(answer)["error"]["details"]["limit_bytes"] == cap
    assert _stored(tmp_path) == []


def test_a_body_shorter_than_it_claimed_changes_nothing(tmp_path: Path) -> None:
    """Truncated uploads store nothing, and a truncated delete deletes nothing."""
    app = _Watched(_server_app(tmp_path))
    run_id = "01JREQUESTLIMITS000000000B"
    upload = _form(_capsule_zip(run_id, 256 * KIB))
    delete = json.dumps({"run_ids": [run_id]}).encode()

    def cut_off(path: str, headers: list[tuple[str, str]], body: bytes) -> None:
        app.read.clear()
        status, _ = _exchange(port, "POST", path, AUTH + headers, body, close_once=app.read)
        assert not 200 <= status < 300

    with _serving(app) as port:
        half = upload[: len(upload) // 2]
        cut_off("/v0/capsules", MULTIPART + _length(len(upload)), half)
        cut_off("/v0/capsules", MULTIPART + CHUNKED, _chunked(half, end=False))
        assert _exchange(port, "GET", "/livez", [])[0] == 200
    assert _stored(tmp_path) == []

    with _serving(app) as port:
        assert _exchange(
            port, "POST", "/v0/capsules", AUTH + MULTIPART + _length(len(upload)), upload
        )[0] == 201
        # Complete JSON, but less than was announced: not a request to act on.
        cut_off(BULK, JSON + _length(len(delete) + 500), delete)
        cut_off(BULK, JSON + CHUNKED, _chunked(delete, end=False))
        assert _exchange(port, "GET", "/livez", [])[0] == 200
    # Looked at once the server has stopped: nothing is still on its way to delete.
    assert _stored(tmp_path) == [run_id]

    # The same delete, sent whole, does remove it.
    with _serving(app) as port:
        status, answer = _exchange(port, "POST", BULK, AUTH + JSON + _length(len(delete)), delete)
    assert status == 200, answer
    assert json.loads(answer)["results"][0]["outcome"] == "deleted", answer
    assert _stored(tmp_path) == []


def test_bytes_past_the_declared_length_are_not_read_as_body(tmp_path: Path) -> None:
    app = _server_app(tmp_path, max_body_bytes=64 * KIB)

    with _serving(app) as port:
        status, _ = _exchange(
            port, "POST", BULK, AUTH + JSON + _length(10), b'{"run_ids"' + b"a" * 256 * KIB
        )
        assert status == 422
        assert _exchange(port, "GET", "/livez", [])[0] == 200


@pytest.mark.parametrize(
    "framing",
    [
        [("Content-Length", "abc")],
        [("Content-Length", "-1")],
        [("Content-Length", "1, 2")],
        [("Content-Length", "\xb2")],
        [("Content-Length", "9" * 5000)],
        [("Content-Length", "2"), ("Content-Length", "3")],
        [("Content-Length", "2"), ("Transfer-Encoding", "chunked")],
    ],
    ids=["letters", "negative", "list", "superscript", "very-long", "two", "both"],
)
def test_bad_framing_is_refused_and_the_server_carries_on(
    tmp_path: Path, framing: list[tuple[str, str]]
) -> None:
    app = _server_app(tmp_path)

    with _serving(app) as port:
        status, _ = _exchange(port, "POST", BULK, AUTH + JSON + framing, b"{}", half_close=True)
        assert status in {0, 400, 413}
        assert _exchange(port, "GET", "/livez", [])[0] == 200


@pytest.mark.parametrize("length", ["\xb2", "9" * 5000, "abc", "-1", "5"])
@pytest.mark.parametrize("app_name", ["server", "serve"])
def test_a_length_header_no_parser_checked_does_not_lift_the_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, app_name: str, length: str
) -> None:
    """Another ASGI server may pass what uvicorn refuses; the bytes still count."""
    if app_name == "server":
        app = _server_app(tmp_path, max_body_bytes=4 * KIB)
        path, token = BULK, TOKEN
    else:
        monkeypatch.setenv("NOVA_SERVE_MAX_BODY_BYTES", str(4 * KIB))
        token = "s" * 43
        app = create_serve_app(token=token, capsule_dir=tmp_path, db_path=tmp_path / "r.db")
        path = "/api/dashboards/validate"

    answer = send_request(
        app,
        "POST",
        path,
        chunks=[b"a" * KIB] * 8,
        headers={
            "authorization": f"Bearer {token}",
            "content-type": "application/json",
            "content-length": length,
        },
        chunked=True,
    )

    assert answer.status == 413, (answer.status, answer.body[:200])


# ---------- at the same time ----------


def test_requests_over_and_within_the_limit_at_once_are_all_answered_right(tmp_path: Path) -> None:
    pytest.importorskip("prometheus_client")
    cap, upload_cap = 64 * KIB, 4 * MIB
    app = _server_app(tmp_path, max_body_bytes=cap, ingest={"max_upload_bytes": upload_cap})
    scores = "/v0/capsules/01JREQUESTLIMITS000000000C/scores"
    big = b"a" * (cap + 1)
    long_body = _form(b"a" * upload_cap * 2)[: upload_cap + FRAMING + 1]
    uploads = [f"01JREQUESTLIMITS00000000C{i:02d}" for i in range(6)]
    calls: list[tuple[int, str, list[tuple[str, str]], bytes]] = []
    for run_id in uploads:
        form = _form(_capsule_zip(run_id, 2 * MIB))
        calls.append((201, "/v0/capsules", AUTH + MULTIPART + _length(len(form)), form))
    ask = b'{"run_ids": ["nope"], "dry_run": true}'
    calls += [(200, BULK, AUTH + JSON + _length(len(ask)), ask)] * 8
    calls += [(413, BULK, AUTH + JSON + _length(cap + 1), b"")] * 4
    calls += [(413, BULK, AUTH + JSON + CHUNKED, _chunked(big, end=False))] * 4
    calls += [(413, scores, AUTH + JSON + CHUNKED, _chunked(big, end=False))] * 2
    calls += [(413, "/v0/capsules", AUTH + MULTIPART + _length(upload_cap + 1), b"")] * 2
    calls += [(413, "/v0/capsules", AUTH + MULTIPART + CHUNKED, _chunked(long_body, end=False))] * 3
    calls += [(401, "/v0/capsules", MULTIPART + _length(upload_cap * 64), b"")] * 3
    calls += [(401, BULK, JSON + CHUNKED, b"")] * 3
    start = threading.Barrier(len(calls))

    def send(call: tuple[int, str, list[tuple[str, str]], bytes]) -> tuple[int, str, int]:
        expected, path, headers, body = call
        start.wait(30)
        return expected, path, _exchange(port, "POST", path, headers, body)[0]

    with _serving(app) as port, ThreadPoolExecutor(len(calls)) as pool:
        results = list(pool.map(send, calls))
        assert _exchange(port, "GET", "/livez", [])[0] == 200
        assert _exchange(port, "POST", BULK, AUTH + JSON + _length(len(ask)), ask)[0] == 200

    assert [(e, p, got) for e, p, got in results if got != e] == []
    assert _stored(tmp_path) == sorted(uploads)

    def counted(route: str, status: int) -> float:
        labels = {"app": "server", "route": route, "method": "POST", "status": str(status)}
        return app.state.http_metrics.registry.get_sample_value(
            "nova_http_requests_total", labels
        )

    template = "/v0/capsules/{run_id}/scores"
    assert counted(BULK, 413) == 8
    assert counted(BULK, 401) == 3
    assert counted(template, 413) == 2
    assert counted("/v0/capsules", 413) == 5
    assert counted("/v0/capsules", 401) == 3
    for encoding, rejected in (("zip", 8), ("json", 2)):
        labels = {"app": "server", "encoding": encoding, "outcome": "rejected"}
        assert (
            app.state.http_metrics.registry.get_sample_value("nova_ingest_events_total", labels)
            == rejected
        )
