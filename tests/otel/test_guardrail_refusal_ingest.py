"""NeMo Guardrails rail shapes that the recorded exports do not hold.

The attribute names follow ``nemoguardrails`` 0.25.0
(``nemoguardrails/tracing/constants.py``). Its IORails engine sets ``rail.stop``
only on a rail that blocks (``guardrails/telemetry.py:mark_rail_stop``); the
LLMRails engine writes it as a boolean on every rail (``tracing/spans.py``). The
recorded exports are covered in ``test_nvidia_interop.py``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from novafabric.otel.genai_ingest import ingest_otlp_json, write_ingest_capsule_finalized
from novafabric.serve.app import create_app

SECRET = "sk-ant-" + "a1b2c3d4e5" * 3


def request_span() -> dict[str, Any]:
    return {
        "name": "guardrails.request",
        "traceId": "a" * 32,
        "spanId": "1" * 16,
        "startTimeUnixNano": "1000000000",
        "endTimeUnixNano": "3000000000",
        "attributes": {"gen_ai.operation.name": "guardrails"},
    }


def rail_span(attrs: dict[str, Any], **extra: Any) -> dict[str, Any]:
    """An IORails rail span: a passing one carries only its type and name."""
    out: dict[str, Any] = {
        "name": "guardrails.rail",
        "traceId": "a" * 32,
        "spanId": "2" * 16,
        "parentSpanId": "1" * 16,
        "startTimeUnixNano": "1000000000",
        "endTimeUnixNano": "2000000000",
        "attributes": {"rail.type": "Input", "rail.name": "jailbreak heuristics", **attrs},
    }
    out.update(extra)
    return out


def export(*spans: dict[str, Any]) -> dict[str, Any]:
    return {"resourceSpans": [{"scopeSpans": [{"scope": {"name": "test"}, "spans": list(spans)}]}]}


def capsule_of(payload: dict[str, Any], tmp_path: Path) -> tuple[Path, dict[str, Any]]:
    capsule, _ = write_ingest_capsule_finalized(ingest_otlp_json(payload), tmp_path)
    return capsule, yaml.safe_load((capsule / "capsule.yaml").read_text())


def events_of(capsule: Path) -> list[dict[str, Any]]:
    path = capsule / "guardrail_events.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_a_block_with_no_model_call_is_still_written(tmp_path: Path) -> None:
    """A rule-based rail refuses without any model call: nothing else is GenAI."""
    token = "loopback-test-token"
    app = create_app(token=token, capsule_dir=tmp_path / "runs", db_path=tmp_path / "r.db")
    client = TestClient(app, headers={"host": "127.0.0.1:4321", "Authorization": f"Bearer {token}"})

    response = client.post(
        "/api/otlp/v1/traces", json=export(rail_span({"rail.stop": True}), request_span())
    )

    body = response.json()
    assert response.status_code == 200
    assert body["spans_ingested"] == 1
    assert [c["status_reasons"] for c in body["capsules"]] == [["guardrail_blocked"]]
    [event] = events_of(tmp_path / "runs" / body["capsule_id"])
    assert (event["guardrail_name"], event["outcome"]) == ("jailbreak heuristics", "blocked")


@pytest.mark.parametrize(
    ("span", "reasons"),
    [
        (rail_span({"rail.stop": "yes"}), ["guardrail_outcome_unknown"]),
        (rail_span({"rail.stop": 0}), ["guardrail_outcome_unknown"]),
        (rail_span({}, status={"code": 2}), ["guardrail_outcome_unknown", "span_error"]),
        (rail_span({}, endTimeUnixNano="0"), ["guardrail_outcome_unknown", "span_end_missing"]),
    ],
)
def test_a_rail_that_does_not_say_it_passed_is_not_success(
    span: dict[str, Any], reasons: list[str], tmp_path: Path
) -> None:
    capsule, manifest = capsule_of(export(request_span(), span), tmp_path)

    assert manifest["status"] == "partial"
    assert manifest["metadata"]["otlp.status_reasons"] == ",".join(reasons)
    assert [e["outcome"] for e in events_of(capsule)] == ["error"]


@pytest.mark.parametrize("attrs", [{}, {"rail.stop": False}])
def test_a_rail_that_let_the_request_through_is_only_counted(attrs: dict[str, Any]) -> None:
    result = ingest_otlp_json(export(request_span(), rail_span(attrs)))

    assert result.status_reasons == []
    assert result.guardrail_events == []
    assert result.genai_spans == 0


def test_rail_content_is_left_out_and_a_secret_in_a_rail_name_is_redacted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    span = rail_span(
        {
            "rail.stop": True,
            "rail.name": f"check {SECRET}",
            "guardrails.rail.reason": "CANARY-REASON",
            "guardrails.rail.input": "CANARY-INPUT",
        },
        events=[{"name": "gen_ai.content.prompt", "attributes": {"content": "CANARY-EVENT"}}],
    )
    result = ingest_otlp_json(export(request_span(), span))
    capsule, _ = write_ingest_capsule_finalized(result, tmp_path)

    stored = b"".join(p.read_bytes() for p in capsule.rglob("*") if p.is_file())
    assert SECRET.encode() not in stored
    assert b"CANARY" not in stored
    assert events_of(capsule)[0]["guardrail_name"].startswith("check ")
    assert {"guardrails.rail.input", "guardrails.rail.reason"} <= set(result.dropped_keys)


def test_a_relay_target_name_is_redacted_before_it_is_bounded(tmp_path: Path) -> None:
    """Cut first, a secret across the 256th character left a part no rule matches."""
    key = "nemo_relay.start.data.target_name"
    payload = export(
        request_span(),
        rail_span({"rail.stop": True, key: "x" * 240 + " " + SECRET}),
        rail_span({"rail.stop": True, key: SECRET}, spanId="3" * 16),
        rail_span({"rail.stop": True, key: "functions.delete_volume"}, spanId="4" * 16),
    )

    capsule, _ = capsule_of(payload, tmp_path)

    text = (capsule / "guardrail_events.jsonl").read_text()
    assert SECRET[:12] not in text
    details = [json.loads(line)["details"] for line in text.splitlines()]
    assert [d.get("target_name") for d in details] == [None, None, "functions.delete_volume"]
    assert [d.get("target_name_withheld", False) for d in details] == [True, True, False]


def test_a_long_name_is_redacted_before_it_is_cut(tmp_path: Path) -> None:
    """The check's own name, its type, a tool's name and an agent's name."""
    long_name = "x" * 240 + " " + SECRET
    payload = export(
        request_span(),
        rail_span({"rail.stop": True, "rail.name": long_name, "rail.type": long_name}),
        rail_span({"rail.stop": True, "rail.name": "y" * 300}, spanId="3" * 16),
        {
            **request_span(),
            "spanId": "4" * 16,
            "attributes": {
                "gen_ai.operation.name": "execute_tool",
                "gen_ai.tool.name": long_name,
            },
        },
        {
            **request_span(),
            "spanId": "5" * 16,
            "attributes": {"gen_ai.operation.name": "chat", "gen_ai.agent.name": long_name},
        },
    )

    capsule, manifest = capsule_of(payload, tmp_path)

    stored = b"".join(p.read_bytes() for p in capsule.rglob("*") if p.is_file())
    assert SECRET[:12].encode() not in stored
    first, plain = events_of(capsule)
    assert first["guardrail_name"].startswith("x" * 240)
    assert manifest["metadata"]["otlp.agent_name"].startswith("x" * 240)
    assert plain["guardrail_name"] == "y" * 255 + "…"
