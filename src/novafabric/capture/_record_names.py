"""The names a content policy may write when it lists what it withheld (internal).

A record's key can be chosen by a program or a server, and so be content itself. A name is
therefore listed only when it is one of these, whatever it looks like; any other becomes
:data:`OTHER_NAME`. The keyed digest of the withheld values still covers the real name.

``tests/capture/test_record_names.py`` fails when a schema or a capture module has a name that is
missing here.
"""

from __future__ import annotations

from typing import Any, Final

__all__ = ["KNOWN_EXTENSIONS", "KNOWN_FIELDS", "OTHER_NAME", "extension_name", "field_name"]

#: Listed for a withheld field whose name is not NovaFabric's.
OTHER_NAME: Final[str] = "(other)"

#: The fields of a model-call record, a tool-call record and an MCP exchange leg.
KNOWN_FIELDS: Final[frozenset[str]] = frozenset({
    "agent_call_id", "arguments", "arguments_schema_ref", "bytes_in", "bytes_out", "cache_hit",
    "cost", "direction", "duration_ms", "endpoint", "error", "extensions", "finished_at",
    "gen_ai.input.messages", "gen_ai.operation.name", "gen_ai.output.messages",
    "gen_ai.request.choice.count", "gen_ai.request.frequency_penalty",
    "gen_ai.request.max_tokens", "gen_ai.request.messages", "gen_ai.request.model",
    "gen_ai.request.presence_penalty", "gen_ai.request.seed", "gen_ai.request.stop_sequences",
    "gen_ai.request.temperature", "gen_ai.request.top_k", "gen_ai.request.top_p",
    "gen_ai.response.choices", "gen_ai.response.finish_reasons", "gen_ai.response.id",
    "gen_ai.response.model", "gen_ai.system", "gen_ai.system_instructions", "gen_ai.tool.call.id",
    "gen_ai.tool.description", "gen_ai.tool.name", "gen_ai.tool.type",
    "gen_ai.usage.input_tokens", "gen_ai.usage.output_tokens", "kind", "latency_ms", "log_level",
    "log_level_source", "mcp", "mcp_exchange_id", "mcp_method", "mcp_protocol_version",
    "model_call_id", "mutates", "mutation_class", "nova.cache", "nova.carbon", "nova.cost",
    "nova.hardware", "nova.judge", "nova.routing", "nova.streaming", "nova.usage",
    "novafabric.mapping_version", "otlp.content_digests", "otlp.content_withheld",
    "otlp.unmapped", "parent_span_id", "payload_digest", "post_state", "pre_state",
    "provider_request_id", "replay_hint", "request_artifact_ref", "response_artifact_ref",
    "result", "result_schema_ref", "retries", "round", "schema_validation", "schema_version",
    "semconv_version", "started_at", "status", "status_message", "tool_call_id",
    "tool_choice_call_ids", "tool_name", "tool_provider", "tool_version", "transport",
})

_PREFIX: Final[str] = "io.novafabric."
#: The extensions NovaFabric writes, without their common prefix.
KNOWN_EXTENSIONS: Final[frozenset[str]] = frozenset({
    "adk_function_call_id", "adk_tool_class", "airflow", "api_surface", "arguments_digest",
    "bedrock.blocks", "bedrock.events", "bedrock.final", "bedrock.http_error", "bedrock.request",
    "bedrock.response_headers", "capture_method", "content", "content_blocks",
    "content_blocks_not_recorded", "echo_recovery", "exception_builtin", "hold", "hold_error_type",
    "hold_executed", "hold_fail_mode", "hold_waited_ms", "ignored_arguments",
    "langchain_result_kind", "langchain_tool_call_id", "langchain_tool_class",
    "langchain_tool_seam", "logical_call_id", "mcp_digest_key_id", "mcp_input_key",
    "mcp_protocol_version", "mcp_session", "mcp_tool_definition_digest", "mlflow", "model_identity",
    "nested_records", "not_servable_reason", "other_tool_calls",
    "ollama.chunks", "ollama.final", "ollama.thinking", "openai_agents_call_id",
    "openai_agents_tool_class", "openai_agents_tool_seam", "provider_finish_reasons",
    "pydantic_ai_tool_call_id", "pydantic_ai_toolset_class", "ray",
    "ray_serve", "ray_train", "record_role", "record_truncated", "refusal",
    "replay.recorded_pack", "replay.rewritten_at_capture", "replay_placeholder", "replay_surface",
    "request_settings",
    "response_not_recorded", "response_status", "response_truncated",
    "result_codec", "result_digest", "result_source",
    "result_source_model_call_id", "sdk_error", "sdk_helper", "smolagents.code_execution",
    "smolagents.managed_agent", "smolagents.outcome_scope", "smolagents.requested_only",
    "stream_body", "stream_complete", "stream_error_event", "stream_failed", "stream_fragments",
    "streamed", "streaming", "temporal", "tool_calls_dropped", "tool_qualname",
    "tool_returned_error", "tool_surface", "transport_kind", "unserved_sdk_surface",
    "usage_not_recorded",
    "wire.request", "wire.response", "within_tool_call_id",
})


def field_name(name: Any) -> str:
    return name if isinstance(name, str) and name in KNOWN_FIELDS else OTHER_NAME


def extension_name(name: Any) -> str:
    known = (
        isinstance(name, str) and name.startswith(_PREFIX)
        and name[len(_PREFIX):] in KNOWN_EXTENSIONS
    )
    return f"extensions.{name if known else OTHER_NAME}"
