# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""What an imported capsule says about itself, and what an import of nothing leaves behind."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pytest
import yaml

pytest.importorskip("fastapi")
pytest.importorskip("starlette")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.otel.genai_ingest import ingest_otlp_json, write_ingest_capsule  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

VALID_TOKEN = "test-token-1234567890abcdef"
AUTH_HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {VALID_TOKEN}"}
TRACE_ID = "0123456789abcdef0123456789abcdef"
START = "1700000000000000000"
END = "1700000001000000000"
# What NovaFabric writes into every import, whatever the export said.
ALWAYS_FILLED = ["manifest.mutating_tool_count", "manifest.working_directory"]


def _span(
    number: int,
    attributes: dict[str, str],
    *,
    start: str | None = START,
    end: str | None = END,
    name: str = "a span",
) -> dict[str, Any]:
    span: dict[str, Any] = {
        "traceId": TRACE_ID,
        "spanId": f"{number:016x}",
        "name": name,
        "attributes": [{"key": k, "value": {"stringValue": v}} for k, v in attributes.items()],
        "status": {"code": 1},
    }
    if start:
        span["startTimeUnixNano"] = start
    if end:
        span["endTimeUnixNano"] = end
    return span


def _export(*spans: dict[str, Any]) -> dict[str, Any]:
    return {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": [{"key": "service.name", "value": {"stringValue": "agent"}}]
                },
                "scopeSpans": [{"spans": list(spans)}],
            }
        ]
    }


def _manifest(tmp_path: Path, payload: dict[str, Any]) -> dict[str, Any]:
    result = ingest_otlp_json(payload, digest_key=b"k" * 32)
    capsule = write_ingest_capsule(result, tmp_path)
    loaded: dict[str, Any] = yaml.safe_load((capsule / "capsule.yaml").read_text("utf-8"))
    return loaded


def _filled(manifest: dict[str, Any]) -> list[str]:
    names: list[str] = json.loads(manifest["metadata"]["otlp.filled_fields"])
    return names


def test_an_import_says_the_environment_is_the_importers(tmp_path: Path) -> None:
    manifest = _manifest(
        tmp_path, _export(_span(1, {"gen_ai.operation.name": "chat", "gen_ai.system": "openai"}))
    )

    assert manifest["metadata"]["otlp.environment_scope"] == "importer"


def test_only_what_was_filled_is_listed(tmp_path: Path) -> None:
    manifest = _manifest(
        tmp_path, _export(_span(1, {"gen_ai.operation.name": "chat", "gen_ai.system": "openai"}))
    )

    assert _filled(manifest) == sorted([*ALWAYS_FILLED, "model_call.semconv_version"])


def test_a_model_call_without_operation_or_times_lists_what_stands_in(tmp_path: Path) -> None:
    manifest = _manifest(
        tmp_path,
        _export(_span(1, {"gen_ai.request.model": "gpt-4o"}, start=None, end=None)),
    )

    assert _filled(manifest) == sorted(
        [
            *ALWAYS_FILLED,
            "manifest.created_at",
            "manifest.duration_ms",
            "manifest.finished_at",
            "model_call.gen_ai.operation.name",
            "model_call.semconv_version",
        ]
    )


def test_a_missing_end_time_fills_the_finish_and_the_duration(tmp_path: Path) -> None:
    manifest = _manifest(
        tmp_path, _export(_span(1, {"gen_ai.operation.name": "chat"}, end=None))
    )

    filled = _filled(manifest)
    assert "manifest.created_at" not in filled
    assert {"manifest.finished_at", "manifest.duration_ms"} <= set(filled)


def test_a_tool_call_lists_the_fields_ingest_writes_for_it(tmp_path: Path) -> None:
    named = {"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": "search"}
    unnamed = {"gen_ai.operation.name": "execute_tool"}
    tool_fields = {
        "tool_call.mutation_class",
        "tool_call.tool_provider",
        "tool_call.tool_version",
    }

    with_name = _filled(_manifest(tmp_path, _export(_span(1, named))))
    assert set(with_name) == {*ALWAYS_FILLED, *tool_fields}
    without_name = _filled(_manifest(tmp_path, _export(_span(2, unnamed))))
    assert set(without_name) == {*ALWAYS_FILLED, *tool_fields, "tool_call.tool_name"}


@pytest.fixture
def capsule_base(tmp_path: Path) -> Path:
    base = tmp_path / "runs"
    base.mkdir()
    return base


@pytest.fixture
def client(capsule_base: Path, tmp_path: Path) -> TestClient:
    app = create_app(
        token=VALID_TOKEN, capsule_dir=capsule_base, db_path=tmp_path / "registry.db"
    )
    return TestClient(app)


def test_an_export_without_genai_spans_is_logged_and_reported(
    client: TestClient, capsule_base: Path, caplog: pytest.LogCaptureFixture
) -> None:
    payload = _export(
        _span(1, {"http.request.method": "GET"}, name="secret-span-name"),
        _span(2, {"mlflow.spanType": '"LLM"'}),
    )

    with caplog.at_level(logging.WARNING):
        response = client.post("/api/otlp/v1/traces", json=payload, headers=AUTH_HEADERS)

    assert response.status_code == 200
    body = response.json()
    assert (body["capsule_id"], body["spans_ingested"], body["spans_skipped"]) == (None, 0, 2)
    # The field a standard OTLP exporter reads: without it a 200 says all was taken.
    assert body["partialSuccess"]["rejectedSpans"] == 2
    assert body["partialSuccess"]["errorMessage"].startswith("0 of 2 spans imported")
    (message,) = [
        r.getMessage() for r in caplog.records if "OTLP trace ingest" in r.getMessage()
    ]
    assert "0 of 2 spans imported" in message
    assert "secret-span-name" not in message  # counts only, nothing the sender named
    assert list(capsule_base.iterdir()) == []


def test_an_empty_export_rejects_nothing(client: TestClient) -> None:
    response = client.post(
        "/api/otlp/v1/traces", json={"resourceSpans": []}, headers=AUTH_HEADERS
    )

    assert response.status_code == 200
    # OTLP: a sender with nothing to send has had nothing rejected.
    assert "partialSuccess" not in response.json()


def test_an_export_with_genai_spans_has_no_partial_success(client: TestClient) -> None:
    payload = _export(
        _span(1, {"gen_ai.operation.name": "chat"}), _span(2, {"http.request.method": "GET"})
    )

    body = client.post("/api/otlp/v1/traces", json=payload, headers=AUTH_HEADERS).json()

    assert (body["spans_ingested"], body["spans_skipped"]) == (1, 1)
    assert "partialSuccess" not in body
