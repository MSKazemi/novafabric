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

"""OTLP content defaults: trace ingest keeps span structure and digests, withholds content.

Digest properties (keys, stability, key loss, diff) are in ``test_otlp_content_digests.py``.

Acceptance criteria:

- With ``NOVA_CAPTURE_LEVEL`` unset, ``minimal``, ``standard`` or unknown, no
  message content, tool argument or result, unknown non-numeric ``gen_ai.*``
  value or span status message from the fixture reaches any capsule file or the
  HTTP response; roles, finish reasons, part types, counts, sizes and token
  counts are kept.
- With ``forensic`` or ``air_gapped`` the content is stored, and the finalize
  credential scan still masks a credential-shaped value inside it.
- The manifest records ``metadata.otlp.content`` and the response carries
  ``content`` and ``content_fields_withheld``; an explicit ``content`` argument
  wins over the level, which is read per call.
- Content keys on a tool span, which no record carries, are listed in
  ``dropped_keys``; span and agent names are cut to ``MAX_NAME_CHARS``.
- JSON and protobuf give the same result; an over-deep value is refused with
  400 and nothing is written.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.otel.content_gate import (
    MAX_NAME_CHARS,
    MAX_SUMMARY_ITEMS,
    WITHHELD_ERROR_MESSAGE,
    WITHHELD_RECORD_KEY,
    ContentMode,
    bound_name,
    keeps_value,
    resolve_content_mode,
    summarize,
)
from novafabric.otel.genai_ingest import (
    GenAIIngestResult,
    OTLPIngestError,
    ingest_otlp_json,
    ingest_otlp_protobuf,
    write_ingest_capsule,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).parents[1] / "fixtures" / "otlp_content_defaults"

#: Marker that matches no credential rule: only the content default can keep it out.
C1 = "sk-test-0000000000000000SYNTHETIC"
#: Credential-shaped marker (``openai-api-key`` rule), assembled at runtime so no
#: source file holds one. The fixture carries a placeholder in its place.
C2 = "sk-" + "SYNTHETIC" + "0" * 26
C2_PLACEHOLDER = "@@C2@@"

CONTENT_KEYS = (
    "gen_ai.request.messages",
    "gen_ai.input.messages",
    "gen_ai.output.messages",
    "gen_ai.response.choices",
    "gen_ai.system_instructions",
)

VALID_TOKEN = "test-token-1234567890abcdef"
AUTH_HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {VALID_TOKEN}"}


@pytest.fixture(autouse=True)
def _default_level(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each test starts from the default level; tests that need another set it."""
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)


def _fixture_text() -> str:
    return (FIXTURES / "traces-content.json").read_text(encoding="utf-8")


def _payload() -> dict[str, Any]:
    payload: dict[str, Any] = json.loads(_fixture_text().replace(C2_PLACEHOLDER, C2))
    return payload


def _spans(payload: dict[str, Any]) -> list[dict[str, Any]]:
    spans: list[dict[str, Any]] = payload["resourceSpans"][0]["scopeSpans"][0]["spans"]
    return spans


def _capsule_bytes(capsule: Path) -> bytes:
    return b"".join(p.read_bytes() for p in sorted(capsule.rglob("*")) if p.is_file())


def _manifest(capsule: Path) -> dict[str, Any]:
    manifest: dict[str, Any] = yaml.safe_load((capsule / "capsule.yaml").read_text())
    return manifest


def _shape(withheld: dict[str, Any]) -> dict[str, Any]:
    """A withheld description without its digest block (covered in test_otlp_content_digests)."""
    return {k: v for k, v in withheld.items() if k != "digest"}


def _is_digest_block(block: Any) -> bool:
    return (
        isinstance(block, dict)
        and block.get("alg") == "hmac-sha256"
        and isinstance(block.get("key_id"), str)
        and len(block["key_id"]) == 16
        and isinstance(block.get("digest"), str)
        and len(block["digest"]) == 64
    )


# ── the fixture ─────────────────────────────────────────────────────────────


def test_the_fixture_carries_both_markers() -> None:
    """The absence checks below are not vacuous: the spans really hold both markers."""
    spans = _spans(_payload())
    assert C2_PLACEHOLDER not in json.dumps(spans)
    chat, tool, llm = (json.dumps(spans[i]) for i in (1, 2, 3))
    assert C1 in chat and C2 in chat
    assert C1 in tool and C1 in llm


def test_only_the_second_marker_is_credential_shaped() -> None:
    from novafabric.capture.secrets import redact_secrets_in_text

    assert redact_secrets_in_text(C1) == C1  # only the content default removes it
    assert C2 not in redact_secrets_in_text(C2)


# ── the switch ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("level", [None, "minimal", "standard", "no-such-level"])
def test_levels_below_forensic_keep_structure_and_digests(
    level: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    if level is not None:
        monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)
    assert resolve_content_mode() is ContentMode.DIGEST
    assert ingest_otlp_json(_payload()).content_mode == "digest"


def test_the_structure_only_mode_name_is_gone() -> None:
    with pytest.raises(ValueError):
        ingest_otlp_json(_payload(), content="structure")


@pytest.mark.parametrize("level", ["forensic", "air_gapped"])
def test_payload_levels_store_content(level: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)
    assert resolve_content_mode() is ContentMode.FULL
    result = ingest_otlp_json(_payload())
    assert result.content_mode == "full"
    assert result.withheld_keys == []


def test_an_explicit_mode_wins_over_the_level(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    assert ingest_otlp_json(_payload(), content="digest").content_mode == "digest"
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "standard")
    assert ingest_otlp_json(_payload(), content=ContentMode.FULL).content_mode == "full"


def test_an_unknown_explicit_mode_is_refused() -> None:
    with pytest.raises(ValueError):
        ingest_otlp_json(_payload(), content="everything")


def test_the_level_is_read_per_call_not_at_import(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    assert resolve_content_mode() is ContentMode.FULL
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "standard")
    assert resolve_content_mode() is ContentMode.DIGEST


# ── default mode: what each record keeps ────────────────────────────────────


def test_default_keeps_the_structure_of_a_chat_span() -> None:
    result = ingest_otlp_json(_payload())
    chat = result.model_calls[0]

    for key in CONTENT_KEYS:
        assert key not in chat, key
    assert chat["gen_ai.request.model"] == "example-model"
    assert chat["gen_ai.usage.input_tokens"] == 21
    assert chat["gen_ai.usage.output_tokens"] == 9
    assert chat["gen_ai.response.finish_reasons"] == ["stop"]
    assert chat["otlp.unmapped"] == {
        "gen_ai.provider.name": "example-provider",
        "gen_ai.conversation.id": "conv-0001",
    }

    withheld = chat[WITHHELD_RECORD_KEY]
    assert set(withheld) == {
        *CONTENT_KEYS,
        "gen_ai.prompt",
        "gen_ai.completion",
        "gen_ai.future.content",
    }
    sent = withheld["gen_ai.input.messages"]
    assert (sent["type"], sent["encoding"], sent["count"]) == ("array", "json", 1)
    assert sent["items"][0]["role"] == "user"
    assert sent["items"][0]["part_types"] == ["text"]
    assert sent["chars"] > len(C1)
    answer = withheld["gen_ai.output.messages"]["items"][0]
    assert (answer["role"], answer["finish_reason"]) == ("assistant", "stop")
    assert answer["part_types"] == ["text", "tool_call"]
    assert answer["tool_calls"] == [{"id": "call_1", "name": "lookup_order"}]
    request = withheld["gen_ai.request.messages"]
    assert (request["type"], request["count"]) == ("array", 1)
    assert "encoding" not in request
    assert request["items"][0]["role"] == "user"
    choice = withheld["gen_ai.response.choices"]["items"][0]
    assert (choice["role"], choice["finish_reason"]) == ("assistant", "stop")
    assert _shape(withheld["gen_ai.prompt"]) == {
        "type": "string",
        "chars": len(f"legacy prompt {C1}"),
    }
    for name, shape in withheld.items():
        assert _is_digest_block(shape["digest"]), name
    assert C1 not in json.dumps(chat)


def test_default_withholds_tool_arguments_result_and_status_message() -> None:
    (tool,) = ingest_otlp_json(_payload()).tool_calls
    assert tool["tool_name"] == "lookup_order"
    assert tool["gen_ai.tool.call.id"] == "call_1"
    assert tool["status"] == "error"
    assert tool["log_level"] == "error"
    assert tool["error"]["type"] == "OTLPStatusError"
    assert tool["error"]["message"] == WITHHELD_ERROR_MESSAGE
    assert "status_message" not in tool
    assert "otlp.unmapped" not in tool
    withheld = tool[WITHHELD_RECORD_KEY]
    assert set(withheld) == {
        "gen_ai.tool.call.arguments",
        "gen_ai.tool.call.result",
        "status.message",
    }
    arguments = withheld["gen_ai.tool.call.arguments"]
    assert (arguments["type"], arguments["encoding"], arguments["chars"]) == (
        "object",
        "json",
        len(C1),
    )
    assert _shape(withheld["gen_ai.tool.call.result"]) == {
        "type": "string",
        "chars": len(f"no order for {C1}"),
    }
    assert _shape(withheld["status.message"]) == {
        "type": "string",
        "chars": len(f"lookup failed for {C1}"),
    }
    for name, shape in withheld.items():
        assert _is_digest_block(shape["digest"]), name
    assert C1 not in json.dumps(tool)


def test_default_withholds_openinference_content() -> None:
    result = ingest_otlp_json(_payload())
    llm = result.model_calls[1]
    assert llm["gen_ai.request.model"] == "example-model"
    assert "gen_ai.input.messages" not in llm
    assert _shape(llm[WITHHELD_RECORD_KEY]["gen_ai.input.messages"]) == {
        "type": "string",
        "chars": len(f"question about {C1}"),
    }
    assert {"input.value", "output.value"} <= set(result.dropped_keys)


def test_default_lists_what_it_withheld() -> None:
    result = ingest_otlp_json(_payload())
    assert result.withheld_keys == sorted(
        {
            *CONTENT_KEYS,
            "gen_ai.prompt",
            "gen_ai.completion",
            "gen_ai.future.content",
            "gen_ai.tool.call.arguments",
            "gen_ai.tool.call.result",
            "status.message",
        }
    )
    assert result.unmapped_keys == ["gen_ai.conversation.id", "gen_ai.provider.name"]


@pytest.mark.parametrize("mode", list(ContentMode))
def test_content_keys_on_a_tool_span_are_listed_as_dropped(mode: ContentMode) -> None:
    result = ingest_otlp_json(_payload(), content=mode)
    assert "gen_ai.input.messages" in result.dropped_keys
    assert "tool-span message" not in json.dumps(result.tool_calls)


def test_a_status_message_on_a_span_that_did_not_fail_is_not_listed() -> None:
    payload = {
        "resourceSpans": [
            {
                "scopeSpans": [
                    {
                        "spans": [
                            {
                                "name": "chat m",
                                "attributes": {"gen_ai.request.model": "m"},
                                "status": {"code": 1, "message": "fine"},
                            }
                        ]
                    }
                ]
            }
        ]
    }
    result = ingest_otlp_json(payload)
    assert result.withheld_keys == []
    assert WITHHELD_RECORD_KEY not in result.model_calls[0]


def test_an_error_span_without_a_message_keeps_the_generic_text() -> None:
    payload = {
        "resourceSpans": [
            {
                "scopeSpans": [
                    {
                        "spans": [
                            {
                                "name": "execute_tool t",
                                "attributes": {"gen_ai.tool.name": "t"},
                                "status": {"code": 2},
                            }
                        ]
                    }
                ]
            }
        ]
    }
    (tool,) = ingest_otlp_json(payload).tool_calls
    assert tool["error"]["message"] == "span reported STATUS_CODE_ERROR"
    assert WITHHELD_RECORD_KEY not in tool


# ── the gate's pure functions ───────────────────────────────────────────────


@pytest.mark.parametrize(
    ("key", "value", "kept"),
    [
        ("gen_ai.future.count", 3, True),
        ("gen_ai.future.ratio", 2.5, True),
        ("gen_ai.future.flag", True, True),
        ("gen_ai.future.none", None, True),
        ("gen_ai.future.text", "text", False),
        ("gen_ai.future.list", ["a"], False),
        ("gen_ai.future.map", {"a": 1}, False),
        ("novafabric.note", "text", False),
        ("gen_ai.provider.name", "openai", True),
        ("gen_ai.provider.name", "x" * (MAX_NAME_CHARS + 1), False),
        ("gen_ai.request.encoding_formats", ["float", "base64"], True),
        ("gen_ai.usage.input_tokens", "many", True),
        ("novafabric.severity_text", "WARN", True),
        ("gen_ai.conversation.id", {"k": "v"}, False),
        ("langfuse.observation.prompt.name", "movie-critic", True),
        ("langfuse.observation.prompt.name", "x" * (MAX_NAME_CHARS + 1), False),
        ("langfuse.observation.input", "text", False),
    ],
)
def test_unknown_values_fail_closed(key: str, value: Any, kept: bool) -> None:
    assert keeps_value(key, value) is kept


def test_a_summary_is_bounded() -> None:
    summary = summarize([{"role": "user", "content": "x"}] * (MAX_SUMMARY_ITEMS + 44))
    assert summary["count"] == MAX_SUMMARY_ITEMS + 44
    assert len(summary["items"]) == MAX_SUMMARY_ITEMS
    assert summary["items_truncated"] is True
    assert "items_truncated" not in summarize([{"role": "user"}])


def test_a_summary_leaves_out_long_labels() -> None:
    (item,) = summarize([{"role": "r" * 65, "content": "x"}])["items"]
    assert "role" not in item


def test_a_summary_of_text_is_its_type_and_size() -> None:
    assert summarize("plain words") == {"type": "string", "chars": 11}
    assert summarize("[not json") == {"type": "string", "chars": 9}


def test_a_summary_never_holds_the_value() -> None:
    value = json.dumps([{"role": "user", "parts": [{"type": "text", "content": C1}]}])
    assert C1 not in json.dumps(summarize(value))
    assert C1 not in json.dumps(summarize({"role": "user", "content": C1}))


def test_bound_name() -> None:
    assert bound_name("short") == "short"
    cut = bound_name("x" * 1000)
    assert len(cut) == MAX_NAME_CHARS and cut.endswith("…")


# ── names ───────────────────────────────────────────────────────────────────


def _long_name_payload() -> dict[str, Any]:
    padding = "x" * (MAX_NAME_CHARS + 44)
    return {
        "resourceSpans": [
            {
                "scopeSpans": [
                    {
                        "spans": [
                            {
                                "name": "invoke_agent",
                                "attributes": {
                                    "gen_ai.operation.name": "invoke_agent",
                                    "gen_ai.agent.name": f"{padding}{C1}",
                                },
                            },
                            {
                                "name": f"execute_tool {padding}{C1}",
                                "attributes": {"gen_ai.operation.name": "execute_tool"},
                            },
                        ]
                    }
                ]
            }
        ]
    }


@pytest.mark.parametrize("level", [None, "forensic"])
def test_long_span_and_agent_names_are_cut(
    level: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A marker past the name bound is stored in no mode."""
    if level is not None:
        monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)
    result = ingest_otlp_json(_long_name_payload())
    assert result.agent is not None
    assert len(result.agent["agent_name"]) == MAX_NAME_CHARS
    assert len(result.tool_calls[0]["tool_name"]) == MAX_NAME_CHARS

    capsule = write_ingest_capsule(result, tmp_path / "runs")
    assert len(_manifest(capsule)["metadata"]["otlp.agent_name"]) == MAX_NAME_CHARS
    assert C1.encode() not in _capsule_bytes(capsule)


# ── capsules and the HTTP route ─────────────────────────────────────────────


@pytest.fixture
def capsule_base(tmp_path: Path) -> Path:
    base = tmp_path / "runs"
    base.mkdir()
    return base


@pytest.fixture
def client(capsule_base: Path, tmp_path: Path) -> Any:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    return TestClient(
        create_app(token=VALID_TOKEN, capsule_dir=capsule_base, db_path=tmp_path / "registry.db")
    )


def _post(client: Any, payload: dict[str, Any]) -> Any:
    return client.post("/api/otlp/v1/traces", json=payload, headers=AUTH_HEADERS)


def test_default_capsule_and_response_hold_no_marker(client: Any, capsule_base: Path) -> None:
    resp = _post(client, _payload())
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["content"] == "digest"
    assert body["content_fields_withheld"] == ingest_otlp_json(_payload()).withheld_keys
    assert C1 not in resp.text and C2 not in resp.text

    capsule = capsule_base / body["capsule_id"]
    stored = _capsule_bytes(capsule)
    assert C1.encode() not in stored
    assert C2.encode() not in stored
    metadata = _manifest(capsule)["metadata"]
    assert metadata["otlp.content"] == "digest"
    assert len(metadata["otlp.content_key_id"]) == 16
    records = (capsule / "model-calls.jsonl").read_text().splitlines()
    assert all(WITHHELD_RECORD_KEY in json.loads(line) for line in records)


def test_opt_in_stores_content_and_still_masks_credentials(
    client: Any, capsule_base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    resp = _post(client, _payload())
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert (body["content"], body["content_fields_withheld"]) == ("full", [])

    capsule = capsule_base / body["capsule_id"]
    models = (capsule / "model-calls.jsonl").read_text()
    tools = (capsule / "tool-calls.jsonl").read_text()
    assert C1 in models and C1 in tools
    assert C2.encode() not in _capsule_bytes(capsule)
    assert "[REDACTED:openai-api-key" in models
    assert f"event {C1}" not in models  # span events are never stored
    assert _manifest(capsule)["metadata"]["otlp.content"] == "full"


def test_an_over_deep_value_is_refused_and_nothing_is_written(
    client: Any, capsule_base: Path
) -> None:
    invalid = json.loads((FIXTURES / "traces-content-invalid.json").read_text())
    with pytest.raises(OTLPIngestError):
        ingest_otlp_json(invalid)
    resp = _post(client, invalid)
    assert resp.status_code == 400
    assert C1 not in resp.text
    assert list(capsule_base.iterdir()) == []


def test_a_hand_built_result_claims_no_content_mode(tmp_path: Path) -> None:
    capsule = write_ingest_capsule(GenAIIngestResult(), tmp_path)
    assert "otlp.content" not in _manifest(capsule)["metadata"]


@pytest.mark.parametrize("mode", list(ContentMode))
def test_json_and_protobuf_give_the_same_result(mode: ContentMode) -> None:
    pb = pytest.importorskip("opentelemetry.proto.collector.trace.v1.trace_service_pb2")
    from google.protobuf.json_format import ParseDict

    payload = _payload()
    del payload["_comment"]
    for span in _spans(payload):  # protobuf JSON spells ids as base64, OTLP/JSON as hex
        for key in ("traceId", "spanId", "parentSpanId"):
            if key in span:
                span[key] = base64.b64encode(bytes.fromhex(span[key])).decode()
    wire = ParseDict(payload, pb.ExportTraceServiceRequest()).SerializeToString()

    assert ingest_otlp_protobuf(wire, content=mode) == ingest_otlp_json(_payload(), content=mode)


# ── the stated policy: --help, LEVEL_EFFECTS, docs ──────────────────────────


def test_capture_level_help_states_the_otlp_default() -> None:
    from novafabric.cli.main import app

    result = CliRunner().invoke(app, ["policy", "capture-level", "get", "--help"])
    assert result.exit_code == 0, result.output
    assert result.exception is None
    out = " ".join(result.output.split())
    assert "OTLP trace ingest" in out and "withholds message content" in out


def test_capture_level_set_still_refuses_an_unknown_level() -> None:
    from novafabric.cli.main import app

    result = CliRunner().invoke(app, ["policy", "capture-level", "set", "--level", "content"])
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)


def test_level_effects_state_the_otlp_default() -> None:
    from novafabric.policies.capture_level import LEVEL_EFFECTS, CaptureLevel, level_enforcement

    assert "OTLP trace ingest keeps span structure" in LEVEL_EFFECTS[CaptureLevel.STANDARD]
    assert "OTLP trace ingest also stores message content" in LEVEL_EFFECTS[CaptureLevel.FORENSIC]
    assert level_enforcement()["standard"]["effect"] == LEVEL_EFFECTS[CaptureLevel.STANDARD]


def test_the_user_guide_states_the_otlp_default() -> None:
    text = (REPO_ROOT / "docs" / "user-guide.md").read_text(encoding="utf-8")
    start = text.index("### Seal an OTLP trace export as evidence")
    section = text[start : text.index("\n### ", start + 1)]
    assert "withholds message content" in section
    assert "NOVA_CAPTURE_LEVEL=forensic" in section
    assert "Content attributes are stored when the export carries them" not in section
