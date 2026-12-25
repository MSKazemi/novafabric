"""``POST /api/otlp/v1/traces`` repeats what the capsule says about schema URLs."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

pytest.importorskip("fastapi")
pytest.importorskip("starlette")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.otel.genai_ingest import MAX_PRODUCERS, SCHEMA_URL  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

VALID_TOKEN = "test-token-1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {VALID_TOKEN}"}


@pytest.fixture
def capsule_base(tmp_path: Path) -> Path:
    base = tmp_path / "runs"
    base.mkdir()
    return base


@pytest.fixture
def client(capsule_base: Path, tmp_path: Path) -> TestClient:
    app = create_app(token=VALID_TOKEN, capsule_dir=capsule_base, db_path=tmp_path / "r.db")
    return TestClient(app)


def _export(*blocks: tuple[str | None, int]) -> dict[str, Any]:
    """One scope block, holding one chat span, per ``(schemaUrl, trace number)``."""
    scopes = []
    for number, (url, trace) in enumerate(blocks, start=1):
        span = {
            "name": "chat",
            "traceId": f"{trace:032x}",
            "spanId": f"{number:016x}",
            "startTimeUnixNano": "1700000000000000000",
            "endTimeUnixNano": "1700000001000000000",
            "attributes": [{"key": "gen_ai.operation.name", "value": {"stringValue": "chat"}}],
        }
        block: dict[str, Any] = {"scope": {"name": "lib", "version": "1"}, "spans": [span]}
        if url is not None:
            block["schemaUrl"] = url
        scopes.append(block)
    return {"resourceSpans": [{"scopeSpans": scopes}]}


def _post(client: TestClient, payload: dict[str, Any]) -> dict[str, Any]:
    # json.dumps as ASCII, so that a payload can hold an unpaired surrogate.
    response = client.post(
        "/api/otlp/v1/traces",
        content=json.dumps(payload),
        headers={**HEADERS, "Content-Type": "application/json"},
    )
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def test_the_response_repeats_the_capsule_values(client: TestClient, capsule_base: Path) -> None:
    secret = "AKIA" + "IOSFODNN7EXAMPLE"
    urls = [f"https://s.invalid/?k={secret}", "x\x1b[31m\ud800" + "y" * 1000]

    body = _post(client, _export((urls[0], 1), (urls[1], 1), (None, 1), (SCHEMA_URL, 1)))

    capsule = capsule_base / body["capsule_id"] / "capsule.yaml"
    metadata = yaml.safe_load(capsule.read_text(encoding="utf-8"))["metadata"]
    assert body["schema_urls_unknown"] == json.loads(metadata["otlp.schema_urls_unknown"])
    assert body["schema_url_missing_spans"] == int(metadata["otlp.schema_url_missing_spans"]) == 1
    assert secret not in json.dumps(body)
    assert max(len(url) for url in body["schema_urls_unknown"]) == 256


def test_the_response_says_nothing_of_the_known_schema(client: TestClient) -> None:
    body = _post(client, _export((SCHEMA_URL, 1)))

    assert "schema_urls_unknown" not in body
    assert "schema_url_missing_spans" not in body


@pytest.mark.parametrize(
    ("first", "second", "more"),
    [
        (10, 10, 5),  # each capsule lists all of its own; the request does not
        (20, 1, 6),  # one capsule already says "and 5 more"
    ],
)
def test_split_capsules_share_one_bounded_list(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, first: int, second: int, more: int
) -> None:
    monkeypatch.setenv("NOVA_OTLP_SPLIT_TRACES", "1")
    blocks: list[tuple[str | None, int]] = [
        (f"https://s.invalid/a{i:02d}", 1) for i in range(first)
    ]
    blocks += [(f"https://s.invalid/b{i:02d}", 2) for i in range(second)]
    blocks += [(None, 1), (None, 2)]

    body = _post(client, _export(*blocks))

    assert len(body["capsules"]) == 2
    listed = body["schema_urls_unknown"]
    assert len(listed) == MAX_PRODUCERS
    assert all(url.startswith("https://s.invalid/") for url in listed[:-1])
    assert listed[-1] == f"and {more} more"
    assert body["schema_url_missing_spans"] == 2


def test_split_capsules_name_a_shared_url_once(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_OTLP_SPLIT_TRACES", "1")

    body = _post(client, _export(("https://s.invalid/a", 1), ("https://s.invalid/a", 2)))

    assert body["schema_urls_unknown"] == ["https://s.invalid/a"]
