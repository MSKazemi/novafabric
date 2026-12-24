"""The same OTLP trace request sent again gets the capsules it already made (ADR-0344).

Every route test runs for both wire encodings. A digest is bound to the credential, so
the isolation tests use a second, issued token on one server.
"""

from __future__ import annotations

import asyncio
import gzip
import json
import os
import shutil
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi import HTTPException
from fastapi.testclient import TestClient
from tests.serve.test_otlp_split_traces import seal_profile  # noqa: F401

from novafabric.otel import genai_ingest
from novafabric.serve import otlp_resend, token_store
from novafabric.serve.app import create_app

TOKEN = "serve-token-" + "for-resend-tests"
SPLIT = "NOVA_OTLP_SPLIT_TRACES"
Post = Callable[..., Any]


@pytest.fixture(autouse=True)
def _defaults(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.delenv(SPLIT, raising=False)
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)


@pytest.fixture
def base(tmp_path: Path) -> Path:
    path = tmp_path / "runs"
    path.mkdir()
    return path


@pytest.fixture
def client(base: Path, tmp_path: Path) -> TestClient:
    app = create_app(token=TOKEN, capsule_dir=base, db_path=tmp_path / "r.db")
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture(params=["json", "protobuf"])
def encoding(request: pytest.FixtureRequest) -> str:
    if request.param == "protobuf":
        pytest.importorskip("opentelemetry.proto.collector.trace.v1.trace_service_pb2")
    return str(request.param)


def _body(encoding: str, *traces: int, model: str = "m") -> bytes:
    if encoding == "protobuf":
        from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
            ExportTraceServiceRequest,
        )

        request = ExportTraceServiceRequest()
        spans = request.resource_spans.add().scope_spans.add().spans
        for number in traces:
            span = spans.add(
                name="chat", trace_id=number.to_bytes(16, "big"), span_id=number.to_bytes(8, "big"),
                start_time_unix_nano=1_700_000_000_000_000_000,
                end_time_unix_nano=1_700_000_001_000_000_000,
            )
            span.attributes.add(key="gen_ai.request.model").value.string_value = model
        return bytes(request.SerializeToString())
    return json.dumps({"resourceSpans": [{"scopeSpans": [{"spans": [
        {
            "name": "chat", "traceId": f"{number:032x}", "spanId": f"{number:016x}",
            "startTimeUnixNano": "1700000000000000000", "endTimeUnixNano": "1700000001000000000",
            "attributes": [{"key": "gen_ai.request.model", "value": {"stringValue": model}}],
        }
        for number in traces
    ]}]}]}).encode()


@pytest.fixture
def post(client: TestClient, encoding: str) -> Post:
    def send(
        *traces: int, status: int = 200, token: str = TOKEN, zipped: bool = False, model: str = "m"
    ) -> Any:
        body = _body(encoding, *(traces or (1,)), model=model)
        headers = {
            "Host": "127.0.0.1:4321",
            "Authorization": f"Bearer {token}",
            "Content-Type": f"application/{'x-protobuf' if encoding == 'protobuf' else 'json'}",
        }
        if zipped:
            body, headers["Content-Encoding"] = gzip.compress(body), "gzip"
        response = client.post("/api/otlp/v1/traces", content=body, headers=headers)
        assert response.status_code == status, response.text
        return response.json() if status == 200 else response

    return send


def _capsules(base: Path) -> list[str]:
    return sorted(p.name for p in base.iterdir() if (p / "capsule.yaml").is_file())


def _metadata(base: Path, name: str) -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load((base / name / "capsule.yaml").read_text())["metadata"]
    return loaded


def _files(capsule: Path) -> dict[str, bytes]:
    return {str(p.relative_to(capsule)): p.read_bytes() for p in capsule.rglob("*") if p.is_file()}


# ── 1. the same request, the same capsule ────────────────────────────────────


def test_a_request_sent_again_gets_its_capsule_and_a_success(
    post: Post, base: Path, caplog: pytest.LogCaptureFixture
) -> None:
    first = post()
    assert "received_again" not in first
    second, third = post(), post(zipped=True)  # the decoded bytes count, not the wire's

    assert _capsules(base) == [first["capsule_id"]]
    assert (second.pop("received_again"), third.pop("received_again")) == (1, 2)
    assert second == third == first
    assert "partialSuccess" not in second
    assert f"capsule {first['capsule_id']} is kept" in caplog.text


def test_another_request_is_another_capsule(post: Post, base: Path) -> None:
    answers = [post(1), post(2), post(1, model="n")]
    assert sorted(a["capsule_id"] for a in answers) == _capsules(base)
    assert len(_capsules(base)) == 3


def test_a_setting_that_changes_the_result_makes_it_another_request(
    post: Post, base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plain = post(1, 2)
    monkeypatch.setenv(SPLIT, "1")
    split = post(1, 2)
    assert (len(plain["capsules"]), len(split["capsules"])) == (1, 2)
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    full = post(1, 2)
    assert (split["content"], full["content"]) == ("digest", "full")
    assert len(_capsules(base)) == 5
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL")
    again = post(1, 2)
    assert [c["capsule_id"] for c in again["capsules"]] == [
        c["capsule_id"] for c in split["capsules"]
    ]


def test_one_credential_learns_nothing_about_another_one(
    post: Post, base: Path, caplog: pytest.LogCaptureFixture
) -> None:
    other = "issued-token-" + "of-another-sender"
    token_store.issue("other", other, "operate")
    mine = post()
    caplog.clear()
    theirs = post(token=other)

    assert theirs["capsule_id"] != mine["capsule_id"]
    assert theirs.keys() == mine.keys()  # no sign of the other copy
    assert "received again" not in caplog.text
    digests = {_metadata(base, n)["otlp.request_digest"] for n in _capsules(base)}
    assert len(digests) == 2  # nor can the two be matched in the manifests
    assert post(token=other)["capsule_id"] == theirs["capsule_id"]


# ── 2. what the capsule says ─────────────────────────────────────────────────


def test_an_unsealed_capsule_counts_the_copies_and_changes_nothing_else(
    post: Post, base: Path
) -> None:
    name = post()["capsule_id"]
    before, manifest = _files(base / name), _metadata(base, name)
    assert "otlp.request_received_again" not in manifest
    post()
    post()
    after = _files(base / name)
    assert _metadata(base, name) == {**manifest, "otlp.request_received_again": "2"}
    assert {k for k in before if before[k] != after[k]} == {"capsule.yaml"}
    assert before.keys() == after.keys()


def test_a_sealed_capsule_is_not_touched(
    post: Post, base: Path, seal_profile: Path, caplog: pytest.LogCaptureFixture  # noqa: F811
) -> None:
    first = post()
    assert first["sealed"] is True
    capsule = base / first["capsule_id"]
    before = _files(capsule)
    second = post()
    assert (second["sealed"], second["received_again"]) == (True, 1)
    assert _files(capsule) == before
    assert "received again" in caplog.text


# ── 3. copies at the same time, failures and deletions ───────────────────────


def _slow_writes(monkeypatch: pytest.MonkeyPatch, before: Callable[[int], None]) -> list[str]:
    real = genai_ingest.write_ingest_capsule_finalized
    ids: list[str] = []

    def write(result: Any, base_dir: Path, **kwargs: Any) -> Any:
        ids.append(kwargs["run_id"])
        before(len(ids))
        return real(result, base_dir, **kwargs)

    monkeypatch.setattr(genai_ingest, "write_ingest_capsule_finalized", write)
    return ids


def test_copies_that_arrive_together_make_one_capsule(
    client: TestClient, post: Post, base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writes = _slow_writes(monkeypatch, lambda _: time.sleep(0.5))
    with client, ThreadPoolExecutor(4) as pool:  # one event loop for all of them
        answers = [f.result() for f in [pool.submit(post) for _ in range(4)]]
    assert len(writes) == 1
    assert {a["capsule_id"] for a in answers} == set(_capsules(base)) == set(writes)


def test_a_failed_attempt_does_not_block_the_retry(
    post: Post, base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail_first(number: int) -> None:
        if number == 1:
            raise OSError("no space left")

    _slow_writes(monkeypatch, fail_first)
    post(status=500)
    assert _capsules(base) == []
    answer = post()
    assert _capsules(base) == [answer["capsule_id"]]
    assert "received_again" not in answer  # nothing was kept from before


def test_a_retry_writes_only_the_capsule_that_is_missing(
    post: Post, base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail_second(number: int) -> None:
        if number == 2:
            raise OSError("no space left")

    monkeypatch.setenv(SPLIT, "1")
    writes = _slow_writes(monkeypatch, fail_second)
    first = post(1, 2, 3)
    assert first["partialSuccess"]["rejectedSpans"] == 1
    second = post(1, 2, 3)
    assert "partialSuccess" not in second
    assert len(writes) == 4  # three, and the one that failed
    ids = [c["capsule_id"] for c in second["capsules"]]
    assert ids[0] == first["capsules"][0]["capsule_id"]
    assert ids[2] == first["capsules"][2]["capsule_id"]
    assert sorted(ids) == _capsules(base)


@pytest.mark.parametrize("died", ["before the manifest", "after the manifest"])
def test_an_attempt_that_died_is_finished_by_the_retry(
    died: str, post: Post, base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A killed server never reaches ``finish``; the capsule on disk decides."""
    with monkeypatch.context() as patched:
        patched.setattr(otlp_resend, "finish", lambda *_: None)
        first = post()["capsule_id"]
    if died == "before the manifest":
        (base / first / "capsule.yaml").unlink()
    second = post()["capsule_id"]
    assert (second == first) is (died == "after the manifest")
    assert _capsules(base) == [second]


def test_a_deleted_capsule_is_not_brought_back(
    post: Post, base: Path, caplog: pytest.LogCaptureFixture
) -> None:
    name = post()["capsule_id"]
    shutil.rmtree(base / name)
    answer = post()
    assert list(base.iterdir()) == []
    assert answer["capsules"] == [{"capsule_id": None, "deleted": True}]
    assert (answer["capsule_id"], answer["spans_ingested"], answer["sealed"]) == (None, 0, False)
    assert "partialSuccess" not in answer  # an exporter must not try again
    assert f"{name} has been deleted and is not written again" in caplog.text


def test_a_second_copy_waits_for_a_lock_another_process_holds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``flock`` is per open file, so a second descriptor stands for a second process."""
    monkeypatch.setattr(otlp_resend, "MAX_WAIT_S", 0.2)
    digest = "AB" * 32
    held = otlp_resend._try_lock(digest)
    assert held is not None

    async def attempt() -> None:
        async with otlp_resend.exclusive(digest):
            pass

    with pytest.raises(HTTPException) as refused:
        asyncio.run(attempt())
    assert (refused.value.status_code, refused.value.headers) == (503, {"Retry-After": "5"})
    os.close(held)
    asyncio.run(attempt())


def test_a_sender_that_hangs_up_does_not_stop_the_write(
    client: TestClient, base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cancelled request's write goes on, and the retry finds its capsule."""
    started = threading.Event()

    def slow(_: int) -> None:
        started.set()
        time.sleep(0.4)

    writes = _slow_writes(monkeypatch, slow)
    body = _body("json", 1)

    async def call() -> dict[str, Any]:
        sent: list[dict[str, Any]] = []

        async def receive() -> dict[str, Any]:
            return {"type": "http.request", "body": body, "more_body": False}

        async def send(message: Any) -> None:
            sent.append(message)

        scope = {
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
            "scheme": "http", "path": "/api/otlp/v1/traces", "raw_path": b"/api/otlp/v1/traces",
            "root_path": "", "query_string": b"", "client": ("127.0.0.1", 1),
            "server": ("127.0.0.1", 4321),
            "headers": [
                (b"host", b"127.0.0.1:4321"), (b"content-type", b"application/json"),
                (b"authorization", f"Bearer {TOKEN}".encode()),
            ],
        }
        await client.app(scope, receive, send)
        return dict(json.loads(b"".join(m.get("body", b"") for m in sent)))

    async def scenario() -> dict[str, Any]:
        first = asyncio.create_task(call())
        while not started.is_set():
            await asyncio.sleep(0.01)
        first.cancel()
        return await call()

    answer = asyncio.run(scenario())
    assert writes == [answer["capsule_id"]] == _capsules(base)


# ── 4. the index ─────────────────────────────────────────────────────────────


def test_the_index_is_bounded_and_looked_up_by_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(otlp_resend, "MAX_REMEMBERED", 3)
    for number in range(5):
        attempt = otlp_resend.begin(f"{number:064X}", 1)
        assert attempt is not None and attempt.received_before == 0
    with otlp_resend._open() as conn:
        rows = conn.execute("SELECT digest FROM requests ORDER BY seq").fetchall()
        plan = conn.execute(
            "EXPLAIN QUERY PLAN SELECT capsules, received FROM requests WHERE digest = 'x'"
        ).fetchall()
    assert [r[0] for r in rows] == [f"{n:064X}" for n in (2, 3, 4)]
    assert "USING INDEX" in plan[0][3] and "SCAN" not in plan[0][3]


def test_the_index_is_private_and_holds_no_content(post: Post) -> None:
    post(model="CANARY-MODEL")
    path = otlp_resend.index_path()
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.parent.stat().st_mode & 0o777 == 0o700
    for file in path.parent.iterdir():
        data = file.read_bytes()
        assert b"CANARY-MODEL" not in data and TOKEN.encode() not in data


def test_a_broken_index_does_not_fail_the_ingest(
    post: Post, base: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = otlp_resend.index_path()
    path.parent.mkdir(parents=True)
    path.write_bytes(b"not a database, but long enough to be read as one" * 100)
    assert post()["capsule_id"] != post()["capsule_id"]
    assert len(_capsules(base)) == 2
    assert "the request index is not usable" in caplog.text


def test_without_a_digest_key_every_request_is_new(
    post: Post, base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(otlp_resend, "request_digest", lambda *_, **__: None)
    names = {post()["capsule_id"], post()["capsule_id"]}
    assert len(names) == 2
    assert all("otlp.request_digest" not in _metadata(base, n) for n in names)
