"""OTLP/HTTP routes of ``nova serve``: gzip bodies and malformed span times.

Exporters commonly compress, so ``Content-Encoding: gzip`` must import. The route
cap bounds the *decompressed* bytes (a small body can expand a thousandfold), and
an encoding that is not decoded is a 415 naming it, not "invalid JSON".

``nova server`` has no OTLP route, so there is nothing to test there.
"""

from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import Any

import pytest
import yaml

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.otel import genai_ingest, logs_ingest  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.server.body_budget import BodyBudgetMiddleware  # noqa: E402

TOKEN = "test-token-1234567890abcdef"
HEADERS = {
    "host": "127.0.0.1:4321",
    "Authorization": f"Bearer {TOKEN}",
    "content-type": "application/json",
}
GZIP = {**HEADERS, "content-encoding": "gzip"}
FIXTURES = Path(__file__).parents[1] / "fixtures" / "otlp"
TRACES = (FIXTURES / "genai-traces-valid.json").read_bytes()
LOGS = json.dumps(
    {"resourceLogs": [{"scopeLogs": [{"logRecords": [{"body": {"stringValue": "x" * 400}}]}]}]}
).encode()
ROUTES = [("/api/otlp/v1/traces", TRACES), ("/api/otlp/v1/logs", LOGS)]


@pytest.fixture
def capsules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("NOVAFABRIC_OTLP_LOG_DIR", str(tmp_path / "logs"))
    d = tmp_path / "runs"
    d.mkdir()
    return d


@pytest.fixture
def client(capsules: Path, tmp_path: Path) -> TestClient:
    return TestClient(
        create_app(token=TOKEN, capsule_dir=capsules, db_path=tmp_path / "registry.db")
    )


@pytest.mark.parametrize(("route", "body"), ROUTES)
@pytest.mark.parametrize("encoding", ["gzip", "x-gzip", "GZIP"])
def test_gzip_body_is_imported(
    client: TestClient, route: str, body: bytes, encoding: str
) -> None:
    resp = client.post(
        route, content=gzip.compress(body), headers={**HEADERS, "content-encoding": encoding}
    )
    assert resp.status_code == 200, resp.text


@pytest.mark.parametrize(("route", "body"), ROUTES)
def test_cap_applies_to_the_decompressed_bytes(
    client: TestClient,
    capsules: Path,
    monkeypatch: pytest.MonkeyPatch,
    route: str,
    body: bytes,
) -> None:
    packed = gzip.compress(body + b" " * 100_000)
    cap = len(body) + 1000
    assert len(packed) < cap
    monkeypatch.setattr(genai_ingest, "MAX_OTLP_TRACES_BYTES", cap)
    monkeypatch.setattr(logs_ingest, "MAX_REQUEST_BYTES", cap)
    resp = client.post(route, content=packed, headers=GZIP)
    assert resp.status_code == 413, resp.text
    assert list(capsules.iterdir()) == []


def test_decompressed_body_at_the_cap_is_imported(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(genai_ingest, "MAX_OTLP_TRACES_BYTES", len(TRACES))
    resp = client.post("/api/otlp/v1/traces", content=gzip.compress(TRACES), headers=GZIP)
    assert resp.status_code == 200, resp.text


@pytest.mark.parametrize(
    "packed",
    [
        b"not gzip",
        b"",
        gzip.compress(TRACES)[:-4],
        gzip.compress(TRACES) + b"tail",
        gzip.compress(TRACES) + gzip.compress(b" "),
    ],
    ids=["not-gzip", "empty", "truncated", "trailing-bytes", "second-member"],
)
def test_broken_gzip_is_400_and_writes_nothing(
    client: TestClient, capsules: Path, packed: bytes
) -> None:
    resp = client.post("/api/otlp/v1/traces", content=packed, headers=GZIP)
    assert resp.status_code == 400, resp.text
    assert "gzip" in resp.json()["detail"]
    assert list(capsules.iterdir()) == []


@pytest.mark.parametrize(("route", "body"), ROUTES)
@pytest.mark.parametrize("encoding", ["br", "zstd", "deflate", "gzip, gzip"])
def test_unsupported_encoding_is_415_and_named(
    client: TestClient, capsules: Path, route: str, body: bytes, encoding: str
) -> None:
    resp = client.post(route, content=body, headers={**HEADERS, "content-encoding": encoding})
    assert resp.status_code == 415, resp.text
    assert encoding in resp.json()["detail"]
    assert list(capsules.iterdir()) == []


@pytest.mark.parametrize(("route", "body"), ROUTES)
def test_decompressed_bytes_count_against_the_inflight_budget(
    capsules: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    route: str,
    body: bytes,
) -> None:
    monkeypatch.setenv("NOVA_SERVE_MAX_INFLIGHT_BODY_BYTES", str(1024 * 1024))
    app = create_app(token=TOKEN, capsule_dir=capsules, db_path=tmp_path / "registry.db")
    budget = next(
        m for m in app.user_middleware if m.cls is BodyBudgetMiddleware
    ).kwargs["budget"]
    packed = gzip.compress(body + b" " * 100_000)
    # Other requests hold all but enough for the compressed bytes.
    budget.held = others = budget.limit - len(packed) - 100
    resp = TestClient(app).post(route, content=packed, headers=GZIP)
    assert resp.status_code == 503, resp.text
    assert budget.held == others


# ── span times ───────────────────────────────────────────────────────────────

GOOD_START = "1700000000000000000"
GOOD_END = "1700000001000000000"
BAD_TIMES = ["abc", "", "-1", "1.5", "9" * 25, "9" * 5000, 1.5, True, {}]


def _payload(start: Any, end: Any) -> dict[str, Any]:
    span: dict[str, Any] = {
        "traceId": "a" * 32,
        "spanId": "b" * 16,
        "name": "chat",
        "attributes": [
            {"key": "gen_ai.operation.name", "value": {"stringValue": "chat"}},
            {"key": "gen_ai.request.model", "value": {"stringValue": "m"}},
        ],
    }
    if start is not None:
        span["startTimeUnixNano"] = start
    if end is not None:
        span["endTimeUnixNano"] = end
    return {"resourceSpans": [{"scopeSpans": [{"scope": {"name": "test"}, "spans": [span]}]}]}


def _import(client: TestClient, capsules: Path, start: Any, end: Any) -> dict[str, Any]:
    resp = client.post("/api/otlp/v1/traces", json=_payload(start, end), headers=HEADERS)
    assert resp.status_code == 200, resp.text
    manifest = capsules / resp.json()["capsule_id"] / "capsule.yaml"
    loaded: dict[str, Any] = yaml.safe_load(manifest.read_text())
    return loaded


@pytest.mark.parametrize("bad", BAD_TIMES, ids=lambda v: repr(v)[:12])
def test_malformed_start_time_makes_the_run_partial(
    client: TestClient, capsules: Path, bad: Any
) -> None:
    manifest = _import(client, capsules, bad, GOOD_END)
    assert manifest["status"] == "partial"
    assert manifest["metadata"]["otlp.status_reasons"] == "span_start_invalid"
    assert manifest["created_at"] <= manifest["finished_at"]


@pytest.mark.parametrize("bad", ["abc", True, "9" * 25], ids=["text", "bool", "huge"])
def test_malformed_end_time_is_not_reported_as_missing(
    client: TestClient, capsules: Path, bad: Any
) -> None:
    manifest = _import(client, capsules, GOOD_START, bad)
    assert manifest["status"] == "partial"
    assert manifest["metadata"]["otlp.status_reasons"] == "span_end_invalid"


@pytest.mark.parametrize("absent", [None, 0, "0"])
def test_absent_start_time_is_not_malformed(
    client: TestClient, capsules: Path, absent: Any
) -> None:
    # 0 is the protobuf default, so it means unset.
    manifest = _import(client, capsules, absent, GOOD_END)
    assert manifest["status"] == "success"
    assert manifest["created_at"] == manifest["finished_at"]
