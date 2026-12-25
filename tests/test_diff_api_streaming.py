"""``GET /api/diff`` sends its body in chunks, byte for byte what it sent before (issue #270).

The response of a long comparison is large (95 MB at 100,000 calls per run), and
building it as one ``bytes`` object added to the server's peak memory. The body
is now produced piece by piece. Nothing a client can see may change: the bytes,
the length and type headers, and the status of every refusal, including a value
that cannot be serialized, which must still fail before the first byte. Half a
surrogate pair, as a capsule file can hold, is sent as U+FFFD.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import TypeAdapter
from pydantic_core import PydanticSerializationError

from novafabric.diff._engine import DiffEngine
from novafabric.serve.app import create_app
from novafabric.serve.capsule_loader import load_full_capsule
from novafabric.serve.json_stream import (
    BATCH_ITEMS,
    CHUNK_BYTES,
    iter_json,
    streamed_json_response,
)

TOKEN = "test-token-1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}


def _capsule(
    runs: Path, name: str, *, models: str = "", tools: str = "", env: str = "",
    outputs: dict[str, str] | None = None,
) -> Path:
    cap = runs / name
    cap.mkdir(parents=True)
    (cap / "capsule.yaml").write_text(f"run_id: {name}\n")
    (cap / "env.lock").write_text(env)
    (cap / "model-calls.jsonl").write_text(models)
    (cap / "tool-calls.jsonl").write_text(tools)
    for rel, text in (outputs or {}).items():
        (cap / "outputs").mkdir(exist_ok=True)
        (cap / "outputs" / rel).write_text(text)
    return cap


def _lines(records: list[dict[str, Any]]) -> str:
    return "".join(json.dumps(r) + "\n" for r in records)


def _model(i: int, reply: str, **extra: Any) -> dict[str, Any]:
    return {
        "model_call_id": f"mc-{i}",
        "gen_ai.request.messages": [{"role": "user", "content": f"question {i}"}],
        "gen_ai.response.choices": [{"message": {"content": reply}}],
        **extra,
    }


def _tool(i: int, **extra: Any) -> dict[str, Any]:
    return {"tool_call_id": f"tc-{i}", "tool_name": f"tool-{i}", "result": i, **extra}


def _empty(runs: Path) -> None:
    _capsule(runs, "run-a")
    _capsule(runs, "run-b")


def _mixed(runs: Path) -> None:
    _capsule(
        runs, "run-a",
        models=_lines([_model(1, "same"), _model(2, "before")]) + "not json\n",
        tools=_lines([_tool(1), _tool(2, status="ok"), _tool(3)]),
        env="python: {version: 2024-01-02}\nhost: {os: {1: one, true: yes}, arch: .nan}\n",
        outputs={"out.txt": "a"},
    )
    _capsule(
        runs, "run-b",
        models=_lines([_model(1, "same"), _model(2, "after é ü 漢字 \u2028 \x01")]),
        tools=_lines([
            _tool(1, tool_name="renamed \U0001f600"),
            _tool(2, status={"code": 1e-07, "big": 10**30, "nan": float("nan"), "neg": -0.0}),
        ]),
        env="python: {version: 2025-03-04 05:06:07+01:00}\nhost: {os: !!set {x: null}, arch: 1.0e+16}\n",
        outputs={"out.txt": "b"},
    )


def _long(runs: Path) -> None:
    _capsule(runs, "run-a", models=_lines([_model(i, "before " * 5) for i in range(1500)]))
    _capsule(runs, "run-b", models=_lines([_model(i, "after " * 5) for i in range(1500)]))


FIXTURES = {"empty": _empty, "mixed": _mixed, "long": _long}


def _app(tmp_path: Path) -> FastAPI:
    return create_app(
        token=TOKEN, capsule_dir=tmp_path / "runs", db_path=tmp_path / "registry.db", static_dir=None
    )


def _whole_body(runs: Path) -> bytes:
    """The body as FastAPI serializes the route's dict in one piece."""
    report = DiffEngine().compare(runs / "run-a", runs / "run-b")
    canonical = report.as_dict()
    content = {
        "run_a_id": "run-a", "run_b_id": "run-b", "report": report,
        "summary": canonical["summary"], "sections": canonical["sections"],
        "has_changes": report.has_changes,
        "complete": canonical["complete"],
        "skipped_malformed_lines": canonical["skipped_malformed_lines"],
        "content_not_comparable": canonical["content_not_comparable"],
    }
    reference = FastAPI()

    @reference.get("/body")
    def body() -> dict[str, Any]:
        return content

    with TestClient(reference) as client:
        return client.get("/body").content


@pytest.mark.parametrize("fixture", FIXTURES)
def test_the_body_and_its_headers_are_what_one_piece_serialization_gave(
    tmp_path: Path, fixture: str
) -> None:
    FIXTURES[fixture](tmp_path / "runs")
    with TestClient(_app(tmp_path)) as client:
        res = client.get("/api/diff?run_a=run-a&run_b=run-b", headers=HEADERS)
    expected = _whole_body(tmp_path / "runs")
    assert res.status_code == 200
    assert res.content == expected
    assert res.headers["content-type"] == "application/json"
    assert res.headers["content-length"] == str(len(expected))


def _body_messages(app_: FastAPI, path: str, query: bytes) -> list[bytes]:
    """The body of each ``http.response.body`` message the app sends for a GET."""
    sent: list[bytes] = []
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET",
        "scheme": "http", "path": path, "raw_path": path.encode(), "root_path": "",
        "query_string": query,
        "headers": [(k.lower().encode(), v.encode()) for k, v in HEADERS.items()],
        "client": ("127.0.0.1", 50000), "server": ("127.0.0.1", 4321),
    }

    async def drive() -> None:
        done = asyncio.Event()
        requested = False

        async def receive() -> dict[str, Any]:
            nonlocal requested
            if not requested:
                requested = True
                return {"type": "http.request", "body": b"", "more_body": False}
            await done.wait()
            return {"type": "http.disconnect"}

        async def send(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.body":
                sent.append(message.get("body", b""))
                if not message.get("more_body"):
                    done.set()

        await app_(scope, receive, send)

    asyncio.run(drive())
    return sent


def test_a_long_comparison_is_sent_in_bounded_chunks(tmp_path: Path) -> None:
    _long(tmp_path / "runs")
    sent = _body_messages(_app(tmp_path), "/api/diff", b"run_a=run-a&run_b=run-b")
    assert b"".join(sent) == _whole_body(tmp_path / "runs")
    assert len([c for c in sent if c]) > 5
    # The last batch of pairs may carry a chunk past the mark.
    assert max(len(c) for c in sent) < 2 * CHUNK_BYTES


@pytest.mark.parametrize("fixture", FIXTURES)
def test_a_run_detail_is_sent_as_one_piece_serialization_gave_it(
    tmp_path: Path, fixture: str
) -> None:
    FIXTURES[fixture](tmp_path / "runs")
    content = load_full_capsule(tmp_path / "runs" / "run-b")
    reference = FastAPI()

    @reference.get("/body")
    def body() -> dict[str, Any]:
        return content

    with TestClient(reference) as client:
        expected = client.get("/body").content
    with TestClient(_app(tmp_path)) as client:
        res = client.get("/api/runs/run-b", headers=HEADERS)
    assert res.status_code == 200
    assert res.content == expected
    assert res.headers["content-length"] == str(len(expected))


def test_a_long_run_detail_is_sent_in_bounded_chunks(tmp_path: Path) -> None:
    _long(tmp_path / "runs")
    sent = _body_messages(_app(tmp_path), "/api/runs/run-b", b"")
    assert len([c for c in sent if c]) > 2
    assert max(len(c) for c in sent) < 2 * CHUNK_BYTES


def test_the_encoder_keeps_an_object_with_other_than_string_keys_whole() -> None:
    value = {"a": {1: "one", "b": [1, {2: 3}]}}
    assert b"".join(iter_json(value)) == b'{"a":{"1":"one","b":[1,{"2":3}]}}'


@pytest.mark.parametrize("count", [0, 1, BATCH_ITEMS - 1, BATCH_ITEMS, BATCH_ITEMS + 1, 200])
def test_an_array_reads_the_same_wherever_its_batches_fall(count: int) -> None:
    items = [{"i": i, "t": "é,]["} for i in range(count)]
    encoded = b"".join(iter_json({"items": items}))
    assert encoded == TypeAdapter(dict[str, Any]).dump_json({"items": items})


def test_refusals_keep_their_status(tmp_path: Path) -> None:
    _mixed(tmp_path / "runs")
    with TestClient(_app(tmp_path)) as client:
        url = "/api/diff?run_a=run-a&run_b=run-b"
        assert client.get(url, headers={"host": HEADERS["host"]}).status_code == 401
        assert client.get(url.replace("run-b", "nope"), headers=HEADERS).status_code == 404
        (tmp_path / "runs" / "run-b" / "env.lock").write_text("python: {version: [\n")
        assert client.get(url, headers=HEADERS).status_code == 422


def test_a_surrogate_late_in_a_long_body_is_sent_as_u_fffd(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    tools = [_tool(i) for i in range(1500)]
    _capsule(runs, "run-a", tools=_lines(tools))
    _capsule(runs, "run-b", tools=_lines(tools + [_tool(1500, tool_name="\ud800")]))
    with TestClient(_app(tmp_path), raise_server_exceptions=False) as client:
        res = client.get("/api/diff?run_a=run-a&run_b=run-b", headers=HEADERS)
    assert res.status_code == 200
    assert int(res.headers["content-length"]) == len(res.content)
    assert "\ufffd" in res.text and res.json()["run_a_id"] == "run-a"


def test_a_value_that_cannot_be_serialized_fails_before_the_first_byte() -> None:
    """Late in a long body: it raises before there is a response to send."""
    content = {"run_a_id": "run-a", "report": ["x"] * 100_000 + [object()]}
    with pytest.raises(PydanticSerializationError):
        asyncio.run(streamed_json_response(content))
