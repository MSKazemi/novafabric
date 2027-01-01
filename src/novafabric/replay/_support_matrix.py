"""The mocked-replay support matrix, as data (ADR-0300, ADR-0304, issue #16).

``docs/architecture/replay-modes.md`` carries this table between generated-block
markers; ``scripts/gen_replay_support_matrix.py`` renders it and
``tests/replay/test_support_matrix_is_generated.py`` fails when the page drifts
from this module **or** when a row's claim drifts from the dispatcher's real
patch tables (``SERVED_MODEL_SURFACES`` / ``UNSUPPORTED_MODEL_SURFACES``) or
names an evidence test that does not exist.

Edit the rows here, never the page.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

#: (module, class, attribute) of an SDK method the dispatcher patches.
PatchTarget = tuple[str, str, str]

Replay = Literal["served", "refused", "not intercepted", "capture only"]


@dataclass(frozen=True)
class SurfaceRow:
    """One provider/API surface: what capture records and what replay does."""

    surface: str
    capture: str
    replay: Replay
    replay_note: str
    streaming: str
    asynchronous: str
    status: str
    #: ``tests/<path>.py::<test name>`` entries (validated), or plain prose.
    evidence: tuple[str, ...]
    #: The SDK methods this row speaks for; must match the dispatcher tables.
    patches: tuple[PatchTarget, ...] = field(default_factory=tuple)
    #: Tool surfaces this row speaks for that are served by a *registered
    #: server* rather than a patch (ADR-0306); must match the surfaces
    #: ``MockToolDispatcher.install`` registers.
    servers: tuple[str, ...] = field(default_factory=tuple)


_E2E = "tests/replay/test_model_surface_coverage_e2e.py"
_CONTRACT = "tests/replay/test_mocked_replay_contract.py"
_HELPER = "tests/capture/test_anthropic_stream_helper.py"
_ROUND_TRIP = "tests/replay/test_tool_choice_round_trip_e2e.py"
_CAPTURE = "tests/capture/test_sdk_stream_capture.py"
_ERRORS = "tests/replay/test_recorded_model_errors_replay.py"
_ENDINGS = "tests/replay/test_undelivered_stream_endings.py"
_PY_TOOL = "tests/replay/test_python_tool_replay_e2e.py"
_OVERRIDES = "tests/replay/test_tool_overrides_enforced_e2e.py"
_SLICE4 = "tests/replay/test_slice4_matching_and_echo_contract.py"
_ECHO = "tests/replay/test_echo_and_nested_coverage_e2e.py"
_ADK = "tests/replay/test_adk_tool_replay_e2e.py"
_OAI = "tests/replay/test_openai_agents_tool_replay_e2e.py"
_PYDANTIC = "tests/replay/test_pydantic_ai_tool_replay_e2e.py"
_PYDANTIC_PROBE = "tests/replay/test_pydantic_ai_tool_seam_probe.py"
_HF = "tests/capture/test_hf_inference_capture.py"
_HF_E2E = "tests/replay/test_hf_inference_replay_e2e.py"
_SMOL = "tests/adapters/test_smolagents.py"
_UNSERVED = "tests/replay/test_unservable_model_surfaces_e2e.py"
_OLLAMA = "tests/replay/test_ollama_replay_e2e.py"
_BEDROCK = "tests/replay/test_bedrock_replay_e2e.py"
_BEDROCK_WIRE = "tests/capture/test_bedrock_wire_capture.py"
_BEDROCK_SERVE = "tests/replay/test_bedrock_serving.py"
_LC = "tests/replay/test_langchain_tool_replay_e2e.py"
_LC_OBSERVED = "tests/replay/test_langchain_unwrapped_tool_accounting_e2e.py"
_OAI_OBSERVED = "tests/replay/test_openai_agents_unwrapped_tool_e2e.py"
_LC_MESSAGE = "tests/replay/test_langchain_tool_message_results_e2e.py"
_LC_NESTED = "tests/replay/test_langchain_nested_tool_serving_e2e.py"
_ADK_NESTED = "tests/replay/test_adk_nested_tool_serving_e2e.py"
_OAI_NESTED = "tests/replay/test_openai_agents_nested_tool_serving_e2e.py"
_OAI_GUARDS = "tests/adapters/test_openai_agents_agent_tool_guards.py"
_COVERAGE = "tests/replay/test_nested_coverage_upfront.py"
_LG_COMMAND = "tests/replay/test_langgraph_command_results_e2e.py"
_LAST_CALL = "tests/replay/test_tool_result_last_call_gap_e2e.py"
_ECHO_RECOVERY = "tests/replay/test_tool_result_echo_recovery.py"
_CHILDNET = "tests/replay/test_child_process_network.py"
_HERMETIC = "tests/replay/test_hermetic_replay.py"
_LG_ADAPTER = "tests/replay/test_langgraph_adapter_replay_e2e.py"
_GEMINI = "tests/replay/test_gemini_vertex_not_servable_e2e.py"
_UNSERVED_NET = "tests/replay/test_unserved_network.py"
_WIRE = "tests/replay/test_generic_wire_replay_e2e.py"
_WIRE_UNIT = "tests/replay/test_wire_serving.py"
_AIOHTTP = "tests/replay/test_aiohttp_wire.py"
_WIRE_CLIENT = "tests/replay/test_wire_custom_transport_e2e.py"
_CLIENT_UNIT = "tests/replay/test_client_transport_serving.py"
_FAITHFUL = "tests/replay/test_faithful_requires_evidence.py"
_MCP_SDKS = "tests/replay/test_mcp_sdk_versions_e2e.py"
#: Installed SDKs against a loopback provider with synthetic payloads, never a vendor.
_PROVIDER = "tests/replay/test_provider_conformance.py"

ROWS: tuple[SurfaceRow, ...] = (
    SurfaceRow(
        surface="OpenAI Chat Completions `create`",
        capture=(
            "SDK hook: full response incl. `tool_calls`; a streamed response is "
            "folded into one record (`nova.streaming`)"
        ),
        replay="served",
        replay_note="",
        streaming=(
            "served: the record is replayed as chunks (usage chunk when requested); "
            "a stream that never delivered a finish reason is recorded with "
            "`finish_reason: null` and served without a finish-reason or usage chunk"
        ),
        asynchronous="served",
        status="works today",
        evidence=(
            f"{_ROUND_TRIP}::test_openai_tool_calls_round_trip_through_capture_and_mocked_replay",
            f"{_E2E}::test_s14_async_chat_completions_round_trip",
            f"{_E2E}::test_s15_streamed_chat_completions_round_trip",
            f"{_E2E}::test_s15_async_streamed_chat_round_trip",
            f"{_ENDINGS}::test_a_chat_stream_that_never_finished_is_recorded_and_replayed_without_one",
            f"{_PROVIDER}::"
            "test_openai_compatible_replay_serves_every_call_without_reaching_the_provider",
            f"{_PROVIDER}::"
            "test_openai_compatible_async_and_failed_calls_are_recorded_and_served",
        ),
        patches=(
            ("openai.resources.chat.completions", "Completions", "create"),
            ("openai.resources.chat.completions", "AsyncCompletions", "create"),
        ),
    ),
    SurfaceRow(
        surface="OpenAI `chat.completions.stream()` helper",
        capture="through `create(stream=True)`",
        replay="served",
        replay_note="the SDK's own stream accumulator runs on the replayed chunks",
        streaming="served",
        asynchronous="same path, not tested",
        status="works today",
        evidence=(f"{_E2E}::test_s15_chat_stream_helper_round_trip",),
    ),
    SurfaceRow(
        surface="OpenAI Responses API `create`",
        capture=(
            "SDK hook: output text and `function_call` items (as `tool_calls`), "
            "marked `io.novafabric.api_surface: openai.responses`; streamed calls "
            "recorded from the terminal event"
        ),
        replay="served",
        replay_note=(
            "rebuilt `Response`; reasoning and hosted-tool output items are not "
            "recorded, so not served"
        ),
        streaming=(
            "served: the record is replayed as the event sequence, incl. "
            "`responses.stream()`, in the recorded event order (experimental)"
        ),
        asynchronous="served",
        status="works today",
        evidence=(
            f"{_E2E}::test_s16_responses_api_round_trip_with_function_call",
            f"{_E2E}::test_s16_streamed_responses_api_round_trip",
            f"{_CONTRACT}::test_s11_a_chat_recording_is_not_served_to_the_responses_api",
        ),
        patches=(
            ("openai.resources.responses", "Responses", "create"),
            ("openai.resources.responses", "AsyncResponses", "create"),
        ),
    ),
    SurfaceRow(
        surface="OpenAI `chat.completions.parse`, `responses.parse`",
        capture="wire hook: request only",
        replay="refused",
        replay_note="",
        streaming="—",
        asynchronous="refused",
        status="unsupported",
        evidence=(f"{_CONTRACT}::test_s17_unsupported_model_surfaces_are_refused",),
        patches=(
            ("openai.resources.chat.completions", "Completions", "parse"),
            ("openai.resources.chat.completions", "AsyncCompletions", "parse"),
            ("openai.resources.responses", "Responses", "parse"),
            ("openai.resources.responses", "AsyncResponses", "parse"),
        ),
    ),
    SurfaceRow(
        surface="OpenAI legacy `completions.create`",
        capture="wire hook: request only",
        replay="refused",
        replay_note="",
        streaming="refused",
        asynchronous="refused",
        status="unsupported",
        evidence=(
            f"{_CONTRACT}::test_s17_unsupported_model_surfaces_are_refused",
            f"{_PROVIDER}::test_openai_compatible_an_unsupported_method_is_refused_not_sent",
        ),
        patches=(
            ("openai.resources.completions", "Completions", "create"),
            ("openai.resources.completions", "AsyncCompletions", "create"),
        ),
    ),
    SurfaceRow(
        surface=(
            "`with_raw_response` / `with_streaming_response` (any served surface), including "
            "non-streaming `langchain-openai` and `langchain-anthropic` calls (checked "
            "1.8.8 and 1.9.0)"
        ),
        capture=(
            "recorded on its own surface; when not streamed and already read, OpenAI calls "
            "record the model, token counts and finish reason, plus the reply at capture level "
            "`forensic` only, and Anthropic `messages.create` records the reply (experimental); "
            "otherwise without a response"
        ),
        replay="refused",
        replay_note="the caller expects an HTTP response wrapper, which replay cannot build",
        streaming="refused",
        asynchronous="refused",
        status="unsupported",
        evidence=(
            f"{_CONTRACT}::test_s17_unsupported_model_surfaces_are_refused",
            f"{_CAPTURE}::test_raw_response_calls_are_recorded_without_choices",
            "tests/capture/test_openai_raw_response.py::"
            "test_a_raw_response_record_is_never_served",
            "tests/capture/test_anthropic_raw_response.py::"
            "test_a_raw_response_record_is_never_served",
        ),
    ),
    # TODO(v0.115.0): extend the real-SDK tests (tests/replay/test_stream_blocks_anthropic_sdk.py
    # covers a sync `create(stream=True)` only) to non-streamed and async `create` and to
    # recorded errors, then relabel the two experimental Anthropic rows.
    SurfaceRow(
        surface="Anthropic Messages `create` (non-streamed, and async)",
        capture=(
            "SDK hook: full response incl. `tool_use`; finish reason mapped to the "
            "schema enum, raw value kept; a streamed response is folded into one record"
        ),
        replay="served",
        replay_note="raw `stop_reason` served back",
        streaming=(
            "served: the record is replayed as raw stream events; no `message_delta` "
            "/ `message_stop` when the stream delivered no `stop_reason` "
            "(`finish_reason: null`)"
        ),
        asynchronous="served",
        status=(
            "experimental (tested against a stand-in `anthropic` package; no test "
            "runs the real SDK's non-streamed or async `create`)"
        ),
        evidence=(
            f"{_ROUND_TRIP}::test_anthropic_tool_use_round_trips_through_capture_and_mocked_replay",
            f"{_E2E}::test_s14_async_anthropic_messages_round_trip",
            f"{_E2E}::test_s15_streamed_anthropic_messages_round_trip",
            f"{_ENDINGS}::test_an_anthropic_stream_without_a_stop_reason_is_recorded_and_replayed_without_one",
        ),
        patches=(
            ("anthropic.resources.messages", "Messages", "create"),
            ("anthropic.resources.messages", "AsyncMessages", "create"),
        ),
    ),
    SurfaceRow(
        surface="Anthropic Messages streamed `create(stream=True)` (sync, real SDK)",
        capture="SDK hook: the stream is folded into one record when it ends",
        replay="served",
        replay_note=(
            "raw stream events; a plain text stream is compared byte for byte, a citation, "
            "a block the capsule does not hold (by default every `thinking` and "
            "`redacted_thinking` block), a withheld block or a block that arrived in more "
            "pieces than replay serves is reported as not compared"
        ),
        streaming="served",
        asynchronous="not tested against the real SDK (stand-in only; see the row above)",
        status="works today (real SDK in CI: sync text stream)",
        evidence=(
            "tests/replay/test_stream_blocks_anthropic_sdk.py::"
            "test_the_verdict_says_whether_each_block_was_served_as_it_arrived",
        ),
    ),
    SurfaceRow(
        surface=(
            "Anthropic replies with blocks other than `text` / `tool_use` "
            "(for example `thinking`)"
        ),
        capture=(
            "by default only the type and count of such a block are kept, in "
            '`extensions["io.novafabric.content_blocks_not_recorded"]`; with '
            "`NOVA_CAPTURE_LEVEL=forensic` the block is stored as delivered, under "
            '`extensions["io.novafabric.content_blocks"]`, redacted and withheld like other '
            "response text (experimental)"
        ),
        replay="served",
        replay_note=(
            "by default without those blocks, with a warning that the reply is incomplete. "
            "A stored block is served only while it is what was delivered: one that redaction or "
            "masking rewrote, or that a redaction rule matches, is left out with a warning "
            "that says why. The `signature` of a `thinking` block is not read by the rules "
            "for keys without a prefix, which its random text matches by chance; "
            "`redacted_thinking` data often matches one, and such a block is left out. "
            "A block between two text blocks "
            "is served after the joined text; text citations are not kept"
        ),
        streaming="served",
        asynchronous="served",
        status="experimental (tested against a stand-in `anthropic` package)",
        evidence=(
            "tests/capture/test_content_blocks_not_recorded.py::"
            "test_blocks_that_are_not_kept_are_counted_by_type_without_their_content",
            "tests/capture/test_reply_blocks.py::test_every_block_is_served_back_in_its_place",
            "tests/capture/test_reply_blocks.py::"
            "test_a_streamed_reply_is_served_back_with_its_blocks",
            "tests/capture/test_reply_blocks.py::"
            "test_a_secret_in_a_thinking_block_is_redacted_and_the_block_withheld",
        ),
    ),
    SurfaceRow(
        surface="Anthropic `messages.stream()` helper",
        capture=(
            "SDK hook: the final message (text, `tool_use`, usage, stop reason), "
            "folded from the events the workload consumed "
            "(`io.novafabric.sdk_helper`)"
        ),
        replay="served",
        replay_note=(
            "as the SDK's own stream manager over the recorded events; a capsule "
            "with no recorded helper call (captured before this) is refused"
        ),
        streaming="served",
        asynchronous="served",
        status="experimental",
        evidence=(
            f"{_HELPER}::test_a_consumed_stream_records_the_final_message",
            f"{_HELPER}::test_mocked_replay_serves_a_recorded_stream_helper_call",
            f"{_HELPER}::test_mocked_replay_serves_the_async_helper",
            f"{_HELPER}::test_a_capsule_without_recorded_stream_calls_still_refuses_the_helper",
        ),
        patches=(
            ("anthropic.resources.messages", "Messages", "stream"),
            ("anthropic.resources.messages", "AsyncMessages", "stream"),
        ),
    ),
    SurfaceRow(
        surface="Anthropic `beta.messages`",
        capture=(
            "wire hook: the request and the response bytes, with model, usage and "
            "finish reason (as generic wire below, experimental)"
        ),
        replay="refused",
        replay_note=(
            "preflight reports the call as not servable and names the method "
            "(`io.novafabric.unserved_sdk_surface`)"
        ),
        streaming="refused",
        asynchronous="refused",
        status="unsupported",
        evidence=("code: `UNSUPPORTED_MODEL_SURFACES` (checked against stand-in modules only)",),
        patches=(
            ("anthropic.resources.beta.messages", "Messages", "create"),
            ("anthropic.resources.beta.messages", "AsyncMessages", "create"),
            ("anthropic.resources.beta.messages", "Messages", "stream"),
            ("anthropic.resources.beta.messages", "AsyncMessages", "stream"),
        ),
    ),
    SurfaceRow(
        surface=(
            "Recorded model errors on any served surface (rate limit, 4xx, 5xx "
            "after the SDK's retries, timeout, connection error)"
        ),
        capture=(
            "SDK hook: one logical error record with the exception class, status, "
            "parsed body, request id and retry/rate-limit headers "
            "(`io.novafabric.sdk_error`); each HTTP attempt is a transport record"
        ),
        replay="served",
        replay_note=(
            "the same SDK exception class is raised at the recorded position "
            "(allow-listed classes only); transport attempts are never served; an "
            "error that cannot be rebuilt faithfully is refused"
        ),
        streaming=(
            "served: raised at `create` when the SDK raised there; when the stream "
            "failed part-way (an in-stream error event, a dropped connection), the "
            "delivered content is served without closing or terminal events, then "
            "the exception is raised"
        ),
        asynchronous="served",
        status=(
            "works today for OpenAI (real SDK, golden scenario S22); experimental for "
            "Anthropic (stand-in package only); capsules captured before the error "
            "detail was recorded are refused"
        ),
        evidence=(
            f"{_ERRORS}::test_rate_limit_is_replayed_as_rate_limit_error_with_status_429",
            f"{_ERRORS}::test_a_call_retried_twice_then_successful_is_served_as_the_success",
            f"{_ERRORS}::test_recorded_errors_replay_on_every_openai_surface",
            f"{_ERRORS}::test_recorded_anthropic_errors_are_replayed",
            f"{_ERRORS}::test_an_unknown_error_class_fails_closed",
            f"{_ERRORS}::test_legacy_capsule_replays_until_its_unrebuildable_error_then_fails_closed",
            f"{_ERRORS}::test_an_error_event_mid_stream_is_replayed_after_the_delivered_chunks",
            f"{_ERRORS}::test_a_connection_dropped_mid_stream_is_replayed_after_the_delivered_chunks",
            f"{_ERRORS}::test_a_responses_stream_dropped_mid_way_is_replayed",
            f"{_ERRORS}::test_an_anthropic_error_mid_stream_is_replayed",
            f"{_ERRORS}::test_a_mid_stream_error_that_cannot_be_rebuilt_is_refused_before_any_chunk",
            "tests/replay/fidelity/test_fidelity_errors_and_wire.py::test_capture_and_replay_write_the_registered_output",
        ),
    ),
    SurfaceRow(
        surface=(
            "OpenAI Responses API response with `status: failed` or `incomplete`, "
            "or a stream that delivered an `error` event"
        ),
        capture=(
            "SDK hook: the Response's own `status`, `incomplete_details` and `error`, "
            "verbatim (`io.novafabric.response_status`); `failed` is also "
            "`status: error` on the record; a yielded `error` event is kept verbatim "
            "(`io.novafabric.stream_error_event`, `status: error`)"
        ),
        replay="served",
        replay_note=(
            "returned, never raised -- the SDK returns these responses and yields "
            "the `error` event; the recorded status, reason and error are served as "
            "recorded"
        ),
        streaming="served: ends with the recorded terminal event (`response.failed`, "
                  "`response.incomplete`); after an `error` event, the delivered "
                  "events, then that event, and no terminal event",
        asynchronous="served",
        status=(
            "works today; a failed response captured before its status was recorded "
            "is refused (re-capture)"
        ),
        evidence=(
            f"{_ERRORS}::test_a_failed_responses_response_is_returned_not_raised",
            f"{_ERRORS}::test_an_incomplete_responses_response_keeps_its_recorded_reason",
            f"{_ERRORS}::test_a_failed_response_captured_before_its_status_was_recorded_is_refused",
            f"{_ENDINGS}::test_a_responses_error_event_is_recorded_and_replayed_as_delivered",
            "tests/replay/fidelity/test_fidelity_errors_and_wire.py::test_capture_and_replay_write_the_registered_output",
        ),
    ),
    SurfaceRow(
        surface="Non-Python clients via `nova api-proxy`",
        capture=(
            "request and reply, streamed (merged) or not: text, canonical "
            "`tool_calls`, finish reason, token usage with cache counts"
        ),
        replay="capture only",
        replay_note="replay patches Python SDKs",
        streaming="—",
        asynchronous="—",
        status="capture only",
        evidence=("`tests/test_api_proxy.py`",),
    ),
    SurfaceRow(
        surface="Hugging Face `InferenceClient` / `AsyncInferenceClient` (router, Endpoints)",
        capture=(
            "wire hook, the router and Endpoints hosts (any provider route): request, requested "
            "model and selector, status, timing; since ADR-0324 the response too, as generic "
            "wire bytes copied as the workload reads them (never read ahead); the reported model "
            "is read from an OpenAI-shaped reply that names one, the served provider is not "
            "parsed (no response field names it); token counts are read from an OpenAI-shaped "
            "response"
        ),
        replay="served",
        replay_note=(
            "by the generic wire engine (ADR-0324) at the httpx/httpx2 transport, like any "
            "registry model host; tested end to end through the real `InferenceClient` (sync, "
            "async, streamed; the tests skip when `huggingface_hub` is not installed); a "
            "client's lookup of the model on the Hub (`GET huggingface.co/api/models/<id>`, made "
            "with an explicit provider) has no recorded answer: a strict replay refuses it "
            "(`hub_lookup_unserved`) and `--permissive` lets it run; a 2.x client's background "
            "`GET huggingface.co/api/agent-harnesses` is answered with a local 404 and listed as "
            "informational `side_requests_unserved`, never sent; a capsule recorded before "
            "ADR-0324 holds no response, so a strict replay refuses it "
            "(`ModelSurfaceNotServable`, ADR-0319)"
        ),
        streaming="served as the recorded chunks",
        asynchronous="served (httpx transport)",
        status="experimental",
        evidence=(
            f"{_HF}::test_a_hugging_face_record_is_a_generic_wire_call_with_its_response",
            f"{_HF}::test_only_the_two_hugging_face_inference_hosts_are_classified",
            f"{_HF}::test_a_streamed_response_is_not_read_by_the_hook",
            f"{_HF}::test_real_inference_client_sync_chat_is_recorded_once_with_honest_identity",
            f"{_HF}::test_the_reported_model_is_what_the_reply_named_not_what_was_requested",
            f"{_HF_E2E}::test_a_real_inference_client_call_round_trips_through_mocked_replay",
            f"{_HF_E2E}::test_a_model_lookup_on_the_hub_is_refused_not_sent_during_strict_replay",
            f"{_WIRE}::test_a_mistral_chat_completion_round_trips",
        ),
        patches=(
            ("httpx", "HTTPTransport", "handle_request"),
            ("httpx", "AsyncHTTPTransport", "handle_async_request"),
            ("httpx2", "HTTPTransport", "handle_request"),
            ("httpx2", "AsyncHTTPTransport", "handle_async_request"),
            ("httpx", "Client", "_transport_for_url"),
            ("httpx", "AsyncClient", "_transport_for_url"),
            ("httpx2", "Client", "_transport_for_url"),
            ("httpx2", "AsyncClient", "_transport_for_url"),
        ),
    ),
    SurfaceRow(
        surface=(
            "Google Gemini API and Vertex AI over HTTP (`google-genai` REST: "
            "`generativelanguage.googleapis.com`, `[<region>-]aiplatform.googleapis.com`)"
        ),
        capture=(
            "wire hook (`gcp.gemini`, `gcp.vertex_ai`): recorded with its response by the "
            "generic wire layer (row below); `NOVAFABRIC_CAPTURE_WIRE_RESPONSES=off`: request, "
            "status, timing only"
        ),
        replay="served",
        replay_note=(
            "served by the generic wire layer at the `httpx` transport (row below); with "
            "responses off a strict replay **refuses to start** (`ModelSurfaceNotServable`, "
            "ADR-0319) and `--permissive` runs it **live**, reported in "
            "`model_calls_not_servable`; a client using its own `httpx` transport "
            "(`MockTransport`, a delegating `BaseTransport`) is served the same way "
            "(ADR-0324 amendment); a gRPC transport is not recorded, and `grpcio` connects in "
            "native code the network observer does not see, so no replay check fails on it (a "
            "process that opens a `grpcio` channel is named in `network_observation_gaps`, the "
            "coverage is `partial` and the verdict is never `faithful`)"
        ),
        streaming="as the generic wire row",
        asynchronous="as the generic wire row",
        status="experimental",
        evidence=(
            f"{_GEMINI}::test_by_default_the_response_is_recorded_and_the_record_is_servable",
            f"{_GEMINI}::test_without_wire_responses_strict_replay_refuses_it_up_front",
            f"{_GEMINI}::test_without_wire_responses_permissive_runs_it_and_counts_it_not_servable",
            f"{_GEMINI}::test_a_call_through_a_custom_transport_is_served_from_the_capsule",
            f"{_WIRE}::"
            "test_gemini_generate_content_and_an_openai_compatible_local_server_are_served",
            f"{_GEMINI}::test_look_alikes_and_other_google_apis_are_not_gemini_or_vertex",
            f"{_PROVIDER}::test_gemini_replay_serves_every_call_without_reaching_the_provider",
            f"{_PROVIDER}::test_gemini_async_stream_and_tool_calls_are_served_at_forensic",
        ),
    ),
    SurfaceRow(
        surface="Hugging Face `smolagents` tool calls (`novafabric.adapters.smolagents`)",
        capture=(
            "observed per agent step: tool name, argument digest, step outcome; the framework "
            "reports no per-call result, and a `CodeAgent` step is one `python_interpreter` call"
        ),
        replay="not intercepted",
        replay_note="runs **live**; the record carries a surface marker replay does not intercept",
        streaming="run stream preserved; capsule closes when it ends or is abandoned",
        asynchronous="—",
        status="capture only",
        evidence=(
            f"{_SMOL}::test_tool_records_are_observe_only_and_never_a_replay_surface",
            f"{_SMOL}::test_a_real_code_agent_records_one_python_interpreter_call_and_never_the_code",
        ),
    ),
    SurfaceRow(
        surface=(
            "Ollama `/api/chat`, `/api/generate` over `httpx`/`httpx2` (raw HTTP, the "
            "`ollama` SDK, `langchain_ollama`; ADR-0320)"
        ),
        capture=(
            "wire hook: the response too -- text, `tool_calls`, `done_reason`, "
            "`prompt_eval_count`/`eval_count`, marked `io.novafabric.api_surface: "
            "ollama.chat` / `ollama.generate`; a streamed (NDJSON) body is copied as "
            "the workload reads it and recorded when the read ends"
        ),
        replay="served",
        replay_note=(
            "at the httpx transport -- also for a client with its own transport "
            "(`MockTransport`, a delegating `BaseTransport`; ADR-0324 amendment) -- for "
            "registry-matched Ollama hosts (incl. "
            "`OLLAMA_BASE_URL`/`OLLAMA_HOST` at call time) and hosts the capsule "
            "recorded; one queue per endpoint, in order; exhaustion and endpoint "
            "mismatch fail closed; records captured before ADR-0320 (no response) are "
            "never served; every other Ollama endpoint (`/api/embed`, `/v1/...`, `/api/tags`) "
            "is a generic wire call (ADR-0324) in a capsule recorded since; in an older "
            "capsule `/api/embed` is refused like any unserved model call and `/api/tags`, "
            "`/api/show`, `/api/version`, `/api/ps` run no model, so they run live and "
            "their connections are reported (ADR-0319)"
        ),
        streaming=(
            "served as NDJSON in the recorded chunks, ending with the `done` object; "
            "without it when the capture never received one; `stream_bytes` says whether "
            "byte for byte"
        ),
        asynchronous="served",
        status="experimental",
        evidence=(
            f"{_OLLAMA}::test_ollama_chat_and_generate_round_trip_streamed_and_not",
            f"{_OLLAMA}::test_a_tool_calling_ollama_response_round_trips",
            f"{_OLLAMA}::test_an_abandoned_stream_is_recorded_as_such_and_replayed_as_delivered",
            f"{_OLLAMA}::test_ollama_queue_exhaustion_fails_closed",
            f"{_OLLAMA}::test_a_surface_mismatch_fails_closed",
            f"{_OLLAMA}::test_a_record_without_a_response_is_never_served_empty",
            f"{_OLLAMA}::test_the_ollama_sdk_round_trips",
            f"{_OLLAMA}::test_langchain_ollama_round_trips",
            f"{_CLIENT_UNIT}::test_an_ollama_call_through_a_mock_transport_is_served",
        ),
        patches=(
            ("httpx", "HTTPTransport", "handle_request"),
            ("httpx", "AsyncHTTPTransport", "handle_async_request"),
            ("httpx2", "HTTPTransport", "handle_request"),
            ("httpx2", "AsyncHTTPTransport", "handle_async_request"),
            ("httpx", "Client", "_transport_for_url"),
            ("httpx", "AsyncClient", "_transport_for_url"),
            ("httpx2", "Client", "_transport_for_url"),
            ("httpx2", "AsyncClient", "_transport_for_url"),
        ),
    ),
    SurfaceRow(
        surface=(
            "AWS Bedrock `Converse` / `ConverseStream` through `boto3`/botocore "
            "(`bedrock-runtime` client, `langchain_aws.ChatBedrockConverse`)"
        ),
        capture=(
            "urllib3 wire hook: the response too -- text and `toolUse` blocks (canonical "
            "`tool_calls`), `stopReason`, `usage`, the block layout and the rest of the "
            "body; `modelId` from the URL, `inferenceConfig`, `system`/`toolConfig`; marked "
            "`io.novafabric.api_surface: aws.bedrock.converse` / `.converse_stream`; the body "
            "is copied as botocore reads it and recorded when the read ends; SigV4 headers "
            "are never recorded"
        ),
        replay="served",
        replay_note=(
            "at urllib3 `HTTPConnectionPool.urlopen`, for `bedrock-runtime.*` hosts, "
            "`AWS_ENDPOINT_URL_BEDROCK_RUNTIME`/`AWS_ENDPOINT_URL_BEDROCK` at call time and "
            "hosts the capsule recorded; botocore parses the served bytes; one queue per "
            "API, in order, signatures ignored; a recorded HTTP error (e.g. a throttle "
            "botocore retried) is served back as recorded; exhaustion and Converse/"
            "ConverseStream mismatch fail closed; `InvokeModel` is recorded without a "
            "response and refused; control-plane (`bedrock`) calls run no model: not "
            "refused, they run live"
        ),
        streaming=(
            "`ConverseStream`: the recorded events re-encoded as an AWS event stream; an "
            "abandoned stream is flagged `stream_complete: false` and served as delivered; "
            "`stream_bytes` says whether byte for byte, apart from AWS's random padding"
        ),
        asynchronous="— (boto3 is sync; aiobotocore over aiohttp is not served)",
        status="experimental",
        evidence=(
            f"{_BEDROCK}::test_converse_and_converse_stream_round_trip",
            f"{_BEDROCK}::test_a_tool_use_turn_and_its_tool_result_round_trip",
            f"{_BEDROCK}::test_a_different_tool_result_is_reported_by_the_echo_check",
            f"{_BEDROCK}::test_an_abandoned_stream_is_recorded_as_such_and_replayed_as_delivered",
            f"{_BEDROCK}::test_a_recorded_http_error_and_a_throttled_retry_are_served_as_recorded",
            f"{_BEDROCK}::test_bedrock_queue_exhaustion_fails_closed",
            f"{_BEDROCK}::test_converse_stream_where_converse_was_recorded_fails_closed",
            f"{_BEDROCK}::test_invoke_model_is_recorded_without_a_response_and_refused",
            f"{_BEDROCK}::test_a_control_plane_call_runs_no_model_and_is_not_refused",
            f"{_BEDROCK}::test_langchain_chat_bedrock_converse_with_tools_round_trips",
            f"{_BEDROCK_WIRE}::test_an_unread_body_is_not_read_ahead_and_is_recorded_when_read",
            f"{_BEDROCK_SERVE}::test_a_converse_stream_record_is_served_back_event_for_event",
        ),
        patches=(("urllib3.connectionpool", "HTTPConnectionPool", "urlopen"),),
    ),
    SurfaceRow(
        surface=(
            "Any registry model host over `httpx`/`httpx2`, `requests` or `aiohttp` that no "
            "dedicated server claims: Mistral, Cohere, Together, Gemini REST, "
            "OpenAI-compatible local servers, raw HTTP (generic wire, ADR-0324)"
        ),
        capture=(
            "wire hook: the request, a match key (method, path, digest of the canonical "
            "query and body, credentials excluded) and the response: status, allowlisted "
            "headers (never `set-cookie`/`location`), the body as UTF-8 text chunks in read "
            "order, copied as the workload reads it; marked `io.novafabric.api_surface: "
            "generic-wire`; not under an SDK call (the SDK hook records those); "
            "`NOVAFABRIC_CAPTURE_WIRE_RESPONSES=off` records no body"
        ),
        replay="served",
        replay_note=(
            "at the httpx/httpx2 transport, urllib3 `HTTPConnectionPool.urlopen` (how "
            "`requests` sends) and aiohttp `ClientSession._request` (an `aiohttp` response "
            "is stored only when captured with `NOVA_CAPTURE_LEVEL=forensic`; trace configs "
            "and client middlewares do not run for a served call), "
            "only when the capsule holds such a record; an httpx client "
            "with its own transport (`MockTransport`, a delegating `BaseTransport`, an "
            "`HTTPTransport` subclass overriding `handle_request`) is served before that "
            "transport runs, each request served or counted once on its own thread; one ordered "
            "queue; a request that differs in method, `gen_ai.system`, path or canonical "
            "query/body is the `wire_request_mismatch` divergence (strict: refused, never "
            "live; `--permissive`: runs live, counted); headers are ignored; a recorded HTTP "
            "error (e.g. a 429 the client retried) is served back as recorded"
        ),
        streaming=(
            "served as the recorded chunks (SSE, NDJSON or any text framing); `gzip`/`deflate` "
            "streams are served decompressed; a `br`/`zstd` stream over `httpx` or a binary "
            "body is not recorded (refused); over `aiohttp` a redirected response, a body "
            "read with `auto_decompress=False` and compressed, or a request body that is "
            "`FormData`, a file or an iterator is not recorded either"
        ),
        asynchronous=(
            "served (httpx `AsyncClient`; `aiohttp` `ClientSession` when captured with "
            "`NOVA_CAPTURE_LEVEL=forensic`)"
        ),
        status="experimental",
        evidence=(
            f"{_WIRE}::test_a_mistral_chat_completion_round_trips",
            f"{_WIRE}::test_a_streamed_sse_response_is_replayed_with_identical_chunks",
            f"{_WIRE}::"
            "test_gemini_generate_content_and_an_openai_compatible_local_server_are_served",
            f"{_WIRE}::test_a_changed_request_body_at_replay_is_a_divergence_never_live",
            f"{_WIRE}::test_a_changed_request_body_under_permissive_runs_live_and_is_counted",
            f"{_WIRE}::test_changed_volatile_headers_and_credentials_still_match",
            f"{_WIRE}::test_a_recorded_http_error_and_its_retry_are_served_as_recorded",
            f"{_WIRE_UNIT}::test_a_served_record_never_carries_a_header_outside_the_allowlist",
            f"{_WIRE_UNIT}::"
            "test_capture_stores_a_body_only_for_a_logical_call_no_dedicated_server_claims",
            f"{_WIRE_CLIENT}::test_a_call_through_a_custom_transport_is_served_from_the_capsule",
            f"{_WIRE_CLIENT}::"
            "test_a_changed_request_through_a_custom_transport_is_refused_before_it_runs",
            f"{_WIRE_CLIENT}::"
            "test_permissive_counts_a_live_call_through_a_custom_transport_once_and_names_it",
            f"{_CLIENT_UNIT}::"
            "test_a_refused_sdk_call_run_live_is_counted_once_and_never_served_on_the_wire",
            "tests/replay/fidelity/test_fidelity_errors_and_wire.py::"
            "test_capture_and_replay_write_the_registered_output",
            f"{_AIOHTTP}::"
            "test_a_call_is_recorded_with_its_response_and_served_without_the_provider",
            f"{_AIOHTTP}::test_a_stream_is_served_as_delivered",
            f"{_AIOHTTP}::test_a_request_the_capsule_does_not_hold_is_refused",
        ),
        patches=(
            ("httpx", "HTTPTransport", "handle_request"),
            ("httpx", "AsyncHTTPTransport", "handle_async_request"),
            ("httpx2", "HTTPTransport", "handle_request"),
            ("httpx2", "AsyncHTTPTransport", "handle_async_request"),
            ("httpx", "Client", "_transport_for_url"),
            ("httpx", "AsyncClient", "_transport_for_url"),
            ("httpx2", "Client", "_transport_for_url"),
            ("httpx2", "AsyncClient", "_transport_for_url"),
            ("urllib3.connectionpool", "HTTPConnectionPool", "urlopen"),
            ("aiohttp", "ClientSession", "_request"),
        ),
    ),
    SurfaceRow(
        surface=(
            "Registry model calls over `urllib3` directly (e.g. Bedrock "
            "`InvokeModel`) or over `aiohttp` captured below `forensic`, over "
            "`urllib.request`, other providers' gRPC SDKs, a generic-wire body not recorded "
            "(recording off, a `br`/`zstd` stream over `httpx`, binary, over the cap, the "
            "request raised), or a served surface whose response was not recorded"
        ),
        capture="wire hook: request only (and why the response was not recorded)",
        replay="refused",
        replay_note=(
            "not served, so a strict replay **refuses to start** "
            "(`ModelSurfaceNotServable`, exit 1, also under `--dry-run`, which lists "
            "each as `[LIVE] model call (<system>, <host>)`, or as `[intercepted, not "
            "served (no network)]` when replay is sure to answer it without the "
            "network); `--permissive` runs the replay, where a call replay does not "
            "intercept goes **live**, and reports `model_calls_not_servable` per "
            "`gen_ai.system` (ADR-0319); gRPC is not recorded at all"
        ),
        streaming="—",
        asynchronous="—",
        status="not controlled; refused by default",
        evidence=(
            f"{_UNSERVED}::test_p7_strict_replay_refuses_before_spawning",
            f"{_UNSERVED}::test_p7_permissive_runs_live_and_reports_it",
            f"{_UNSERVED}::test_p7_dry_run_lists_the_live_model_call",
            f"{_UNSERVED}::test_mixed_capsule_names_only_the_unserved_system",
            f"{_WIRE}::test_recording_off_stores_no_body_and_strict_replay_refuses_as_before",
        ),
    ),
    SurfaceRow(
        surface="MCP `ClientSession.call_tool` (in-process hook or `nova mcp-proxy`)",
        capture="full result (proxy: verbatim JSON-RPC envelope)",
        replay="served",
        replay_note=(
            "one-to-one; an unmatched call is refused (`--permissive` runs it live only "
            "with `--allow-unknown-mutation`: MCP calls count as `unknown`); "
            "a `tools/call` sent with the SDK's `send_request` or `request` instead is never "
            "served and is handled as an unmatched call (experimental); capture and replay "
            "tested with `mcp` 1.30.0, 2.0.1 and 2.4.1, other versions untested; a message "
            "written to the transport directly, or an MCP client that is not the Python "
            "SDK's session, is not intercepted; "
            "`replay.yaml` `tool_overrides` enforced in-process (experimental, ADR-0306); "
            "arguments matched after secret redaction, raw-equal records first, so an "
            "argument the capsule scanner redacted still matches (experimental, ADR-0306 "
            "slice 4)"
        ),
        streaming="—",
        asynchronous="(async by nature)",
        status="works today",
        evidence=(
            f"{_CONTRACT}::test_s2_model_tool_model",
            f"{_CONTRACT}::test_s4_repeated_identical_calls_consume_distinct_records",
            f"{_CONTRACT}::test_s8_missing_tool_record_fails_closed_even_if_the_workload_swallows_it",
            f"{_CONTRACT}::test_s13_permissive_refuses_an_unmatched_mcp_call_without_the_ladder_flag",
            f"{_FAITHFUL}::test_an_mcp_call_sent_with_send_request_is_never_faithful",
            f"{_MCP_SDKS}::test_a_call_below_call_tool_is_refused_and_never_runs",
            f"{_MCP_SDKS}::test_a_recorded_json_rpc_error_is_the_sdk_error_again",
            f"{_OVERRIDES}::test_dry_run_report_equals_replayed_behaviour",
            f"{_SLICE4}::test_an_mcp_call_whose_argument_the_scanner_redacted_is_served",
            f"{_SLICE4}::test_an_unsealed_capsule_matches_exactly_as_before_redact_then_hash",
        ),
        # `send_request` and `request` are patched too, but only to refuse: they serve
        # nothing, so they are not listed as served surfaces.
        patches=(("mcp.client.session", "ClientSession", "call_tool"),),
    ),
    SurfaceRow(
        surface="Python function declared with `novafabric.capture.record.tool` (ADR-0306)",
        capture=(
            "one `transport: python` record per call; arguments and result kept only at "
            "the `forensic`/`air_gapped` capture level, digests otherwise"
        ),
        replay="served",
        replay_note=(
            "before the function body runs; one-to-one by name and canonical arguments; "
            "JSON-native results up to 1 MiB; an unmatched or unservable call is refused "
            "(`--permissive` runs it live only if a ladder flag permits its declared "
            "mutation class); `replay.yaml` `tool_overrides` enforced in-process; a "
            "boundary that called a model or tool is served too, and the records it "
            "wrote are consumed as covered (`*_calls_covered`, slice 4); a record "
            "written inside a call certain to be served refuses nothing up front and "
            "`--dry-run` lists it `[COVERED by <tool>]` (ADR-0306 r3c)"
        ),
        streaming="refused at decoration (generator functions)",
        asynchronous="served (`async def`)",
        status="experimental",
        evidence=(
            f"{_PY_TOOL}::test_decorated_calls_are_served_and_their_bodies_never_run",
            f"{_PY_TOOL}::test_positional_keyword_and_default_calls_match_and_consume_in_order",
            f"{_PY_TOOL}::test_an_unmatched_call_fails_closed_before_the_body_runs",
            f"{_PY_TOOL}::test_an_unservable_record_fails_closed_naming_the_cause",
            f"{_PY_TOOL}::test_permissive_refuses_an_unmatched_unknown_call_without_the_ladder_flag",
            f"{_OVERRIDES}::test_an_unmatched_intercepted_call_follows_the_owner_rules",
            f"{_PY_TOOL}::test_a_nested_boundary_is_served_and_its_inner_records_are_covered",
            f"{_ECHO}::test_a_nested_boundary_is_served_and_its_nested_model_call_is_covered",
            f"{_ECHO}::test_an_unmarked_nested_call_fails_closed",
            f"{_COVERAGE}::test_engine_dry_run_policy_report_and_summary_agree",
            f"{_COVERAGE}::test_missing_ambiguous_or_unservable_ancestry_covers_nothing",
        ),
        servers=("novafabric.capture.record.tool",),
    ),
    SurfaceRow(
        surface=(
            "Google ADK tool, through the NovaFabric tool plugin "
            "(`novafabric.adapters.google_adk.make_tool_plugin`, ADR-0306 slice 3)"
        ),
        capture=(
            "one `transport: python` record per ADK tool call (`google.adk.tool` "
            "marker, `function_call_id`); arguments and result kept only at the "
            "`forensic`/`air_gapped` capture level, digests otherwise"
        ),
        replay="served",
        replay_note=(
            "through ADK's documented `before_tool_callback` short-circuit, before the "
            "tool body runs; one-to-one by the model's `function_call_id` (same name "
            "and arguments) or by name and canonical arguments; JSON-native results up "
            "to 1 MiB; a call that failed, changed `tool_context.actions` or is "
            "long-running is not served; a call whose body made model/tool calls (an "
            "`AgentTool` running a sub-agent, which inherits the plugin) is served and "
            "the records it wrote are consumed as covered (ADR-0306 r3c); an unmatched "
            "or unservable call is refused (`--permissive` runs it live only if a "
            "ladder flag permits the class the plugin declares); `replay.yaml` "
            "`tool_overrides` enforced; `nova capture python …` capsules (a "
            "`make_google_adk_plugin()` capsule is re-run only from a recorded process "
            "invocation that passes every guard, ADR-0306 Q7, experimental -- not tested "
            "end to end for ADK)"
        ),
        streaming="not served (long-running tools)",
        asynchronous="served (ADK runs every tool on its event loop)",
        status="experimental",
        evidence=(
            f"{_ADK}::test_adk_tool_calls_are_served_and_their_bodies_never_run",
            f"{_ADK}::test_an_unmatched_adk_call_fails_closed_before_the_tool_runs",
            f"{_ADK}::test_the_function_call_id_pairs_identical_calls_by_id",
            f"{_ADK}::test_permissive_runs_an_unmatched_tool_live_only_with_the_ladder",
            f"{_ADK}::test_a_replay_yaml_allow_false_override_holds_under_permissive",
            f"{_ADK}::test_a_adk_call_with_a_nested_record_is_served_and_covers_it",
            f"{_ADK_NESTED}::test_strict_replay_serves_the_agent_tool_and_covers_the_sub_agent",
            f"{_ADK_NESTED}::test_an_unservable_inner_tool_inside_a_served_agent_tool_does_not_refuse",
            f"{_ADK_NESTED}::test_a_record_captured_before_r3c_is_served_without_a_recapture",
            f"{_ADK_NESTED}::test_an_agent_tool_that_is_not_served_runs_nothing_and_fails_closed",
        ),
        servers=("google.adk.tools.BaseTool",),
    ),
    SurfaceRow(
        surface=(
            "OpenAI Agents SDK function tool, through the NovaFabric tool seam "
            "(`novafabric.adapters.openai_agents.wrap_tools`, ADR-0306 slice 3)"
        ),
        capture=(
            "one `transport: python` record per function-tool call (`openai.agents.tool` "
            "marker, the model's `call_id`); arguments and result kept only at the "
            "`forensic`/`air_gapped` capture level, digests otherwise"
        ),
        replay="served",
        replay_note=(
            "by replacing `FunctionTool.on_invoke_tool` on a copy of each tool -- an "
            "**undocumented SDK seam**, checked against `openai-agents` 0.17.x only -- so "
            "the recorded result is returned before the tool body runs; one-to-one by the "
            "model's `call_id` (same name and arguments) or by name and canonical "
            "arguments; JSON-native results up to 1 MiB; a call that raised is not "
            "served; a call whose body made model/tool calls (`Agent.as_tool`) is served "
            "and the records it wrote are consumed as covered (ADR-0306 r3c), unless the "
            "agent tool sets `on_stream`, `hooks`, `session`, `previous_response_id` or "
            "`conversation_id`, or its sub-run paused for approval (read from the SDK's "
            "private `_run_agent_impl` closure and agent-tool state, `openai-agents` "
            "0.24.0; unreadable options are not served); an "
            "unmatched or unservable call is refused (`--permissive` runs it live only if "
            "a ladder flag permits the class declared in `wrap_tools`); `replay.yaml` "
            "`tool_overrides` enforced; tools not passed through `wrap_tools`: next "
            "row; `nova capture python …` capsules (a `register()` capsule is re-run "
            "only from a recorded process invocation that passes every guard, ADR-0306 Q7, "
            "experimental -- not tested end to end for the Agents SDK)"
        ),
        streaming="served (`Runner.run_streamed` reaches the same seam)",
        asynchronous="served (the SDK awaits every tool on its event loop)",
        status="experimental",
        evidence=(
            f"{_OAI}::test_agents_tool_calls_are_served_and_their_bodies_never_run",
            f"{_OAI}::test_an_unmatched_agents_call_fails_closed_before_the_tool_runs",
            f"{_OAI}::test_the_call_id_pairs_identical_calls_by_id",
            f"{_OAI}::test_permissive_runs_an_unmatched_tool_live_only_with_the_ladder",
            f"{_OAI}::test_a_replay_yaml_allow_false_override_holds_under_permissive",
            f"{_OAI}::test_a_agents_call_with_a_nested_record_is_served_and_covers_it",
            f"{_OAI_NESTED}::test_strict_replay_serves_the_agent_tool_and_covers_the_sub_run",
            f"{_OAI_NESTED}::test_a_record_captured_before_r3c_is_served_without_a_recapture",
            f"{_OAI_GUARDS}::test_an_option_with_an_effect_beyond_the_value_is_an_obstacle",
            f"{_OAI_GUARDS}::test_options_that_cannot_be_read_are_an_obstacle",
        ),
        servers=("agents.FunctionTool",),
    ),
    SurfaceRow(
        surface=(
            "OpenAI Agents SDK function tool **not** passed through `wrap_tools` "
            "(`@function_tool`, `FunctionTool`)"
        ),
        capture=(
            "recorded automatically when `agents` is imported (no code change): one "
            "`transport: python` record per call (`openai.agents.tool` marker, "
            "`io.novafabric.openai_agents_tool_seam: observed`, `mutation_class: "
            "unknown`), same payload and codec rules as `wrap_tools`; agents used as "
            "tools (`Agent.as_tool`) are recorded too since ADR-0306 r3c, their sub-run's "
            "model and tool calls marked inside the call"
        ),
        replay="served",
        replay_note=(
            "**served by default** when the record holds a servable result (ADR-0306 r3 "
            "amendment, owner decision 2026-11-21; before, these tools were neither "
            "recorded nor counted and ran live): the same matcher, codec and refusals "
            "as a `wrap_tools` tool declared `unknown`; a capsule whose observed records "
            "cannot be served makes a strict replay **refuse to start** "
            "(`ToolSurfaceNotServed`, also under `--dry-run`); an unmatched call (e.g. a "
            "capsule captured before this, with no tool records) is refused before its "
            "body runs; under `--permissive` it runs **live** only with "
            "`--allow-unknown-mutation`, counted in `tool_calls_live`; an `Agent.as_tool` "
            "call is served like a wrapped one and its sub-run's calls are covered "
            "(ADR-0306 r3c; an unservable one refuses a strict replay up front, where "
            "before r3c the sub-agent ran with its own calls served); the seam patches "
            "the SDK's private `agents.tool._invoke_function_tool_with_metadata` -- "
            "**not an SDK extension point**, checked against `openai-agents` 0.24.0 only"
        ),
        streaming="— (not exercised by the e2e: `Runner.run` only)",
        asynchronous="served (the SDK awaits every tool on its event loop)",
        status="experimental",
        evidence=(
            f"{_OAI_OBSERVED}::test_capture_records_unwrapped_function_tools_as_observed",
            f"{_OAI_OBSERVED}::test_an_agent_used_as_a_tool_is_a_served_boundary_its_inner_tool_is_covered",
            f"{_OAI_NESTED}::test_a_default_level_capsule_whose_outer_result_is_lost_covers_nothing",
            f"{_OAI_NESTED}::test_an_unservable_observed_agent_tool_refuses_up_front_and_runs_nothing",
            f"{_OAI_OBSERVED}::test_strict_replay_serves_unwrapped_function_tools_and_never_runs_their_bodies",
            f"{_OAI_OBSERVED}::test_strict_replay_refuses_to_start_when_unwrapped_results_were_not_recorded",
            f"{_OAI_OBSERVED}::test_a_capsule_without_tool_records_refuses_strict_and_counts_permissive",
            f"{_OAI_OBSERVED}::test_wrapped_and_unwrapped_function_tools_one_record_per_call",
        ),
        servers=("agents.FunctionTool",),
    ),
    SurfaceRow(
        surface=(
            "LangChain / LangGraph tool (`BaseTool`: `@tool`, `StructuredTool`, "
            "subclasses), through the NovaFabric tool seam "
            "(`novafabric.adapters.langchain_tools.wrap_tools`, ADR-0306 slice 3)"
        ),
        capture=(
            "one `transport: python` record per tool call (`langchain.tool` marker, the "
            "model's `tool_call_id`); arguments the model sent (injected state, store, "
            "runtime and call id left out) and the tool body's result kept only at the "
            "`forensic`/`air_gapped` capture level, digests otherwise"
        ),
        replay="served",
        replay_note=(
            "by a generated subclass of each tool's class, on a copy, that overrides "
            "`run`/`arun` and the body hooks `_run`/`_arun` -- **not a LangChain "
            "extension point**, checked against `langchain-core` 1.8.3 and `langgraph` "
            "1.2.23 only -- so the recorded body result is returned before the body runs "
            "and LangChain still builds the `ToolMessage`; direct `invoke`/`ainvoke` and "
            "LangGraph `ToolNode`; one-to-one by the model's `tool_call_id` (same name "
            "and arguments) or by name and canonical arguments; JSON-native results up "
            "to 1 MiB, and a `ToolMessage` the tool returned itself when every field is "
            "JSON (rebuilt with the replayed call's `tool_call_id`, ADR-0306 r3), and a "
            "LangGraph `Command` whose `graph`, `goto` (node names) and `resume` are JSON "
            "and whose `update` values are JSON or lists of `ToolMessage`s answering the "
            "call (rebuilt the same way, ADR-0306 r3b; a `Send` in `goto` or any other "
            "update value is not); a `content_and_artifact` tuple is not; a call that "
            "raised is not "
            "served; a call whose body made model/tool calls (a sub-agent tool, e.g. "
            "deepagents' `task`) is served and the records it wrote are consumed as "
            "covered (`*_calls_covered`, ADR-0306 r3b, the slice-4 rule); an "
            "unmatched or unservable call is refused (`--permissive` runs it live only "
            "if a ladder flag permits the class declared in `wrap_tools`); `replay.yaml` "
            "`tool_overrides` enforced; tools not passed through `wrap_tools`: next "
            "row (`langchain_mcp_adapters` tools are left to the MCP surface); "
            "`nova capture python …` capsules, and LangGraph "
            "`wrap()` capsules re-run from their recorded process invocation when every "
            "guard passes (ADR-0306 Q7, experimental)"
        ),
        streaming="— (tools are not streamed)",
        asynchronous="served (`ainvoke`/`arun`, async tools, `ToolNode` in an async graph)",
        status="experimental",
        evidence=(
            f"{_LC}::test_langchain_tool_calls_are_served_and_their_bodies_never_run",
            f"{_LC}::test_a_langgraph_agent_with_a_served_openai_model_replays_faithfully",
            f"{_LC}::test_an_unmatched_langchain_call_fails_closed_before_the_tool_runs",
            f"{_LC}::test_the_tool_call_id_pairs_identical_calls_by_id",
            f"{_LC}::test_permissive_runs_an_unmatched_tool_live_only_with_the_ladder",
            f"{_LC}::test_a_replay_yaml_allow_false_override_holds_under_permissive",
            f"{_LC}::test_a_langchain_call_with_a_nested_record_is_served_and_covers_it",
            f"{_LG_ADAPTER}::test_wrapped_langchain_tools_are_recorded_and_served_in_an_adapter_capsule",
        ),
        servers=("langchain_core.tools.BaseTool",),
    ),
    SurfaceRow(
        surface=(
            "LangChain / LangGraph tool **not** passed through `wrap_tools` (`@tool`, "
            "`StructuredTool`, `BaseTool` subclasses run by `invoke`/`ainvoke`/`run`/"
            "`arun` or LangGraph `ToolNode`)"
        ),
        capture=(
            "recorded automatically when `langchain_core` is imported (no code "
            "change): one `transport: python` record per tool body execution "
            "(`langchain.tool` marker, `io.novafabric.langchain_tool_seam: observed`, "
            "`mutation_class: unknown`), same payload and codec rules as `wrap_tools` "
            "(values at `forensic`/`air_gapped` only, digests otherwise)"
        ),
        replay="served",
        replay_note=(
            "**served by default** when the record holds a servable result (ADR-0306 "
            "r3 amendment, owner decision 2026-11-21; round 2 never served these): the "
            "same one-to-one matcher, codec and refusals as a `wrap_tools` tool "
            "declared `unknown` -- the body never runs; a capsule whose observed "
            "records cannot be served (captured below `forensic`, so no result was "
            "kept; a failure; a non-JSON result) makes a strict replay **refuse to "
            "start** (`ToolSurfaceNotServed`, exit 1, also under `--dry-run`, which "
            "lists each as `[NOT SERVED] LangChain tool call` with its reason, and "
            "says to capture again); an unmatched call (e.g. a capsule that recorded "
            "no tool calls) is refused before its body runs; under `--permissive` an "
            "unservable or unmatched call runs **live** only with "
            "`--allow-unknown-mutation`, counted in `tool_calls_live` and "
            "`replay_contract.tool_calls_live_by_tool`; a round-2 observed record "
            "that kept its value is served without a re-capture; `allow: false` "
            "refuses an unservable call before its body runs; a record captured "
            "without its result is served from the next recorded model request's echo "
            "when it has exactly the recorded `result_digest` (`model-request-echo`) -- "
            "the result of a run's last tool call never went back to a model, so it "
            "is refused with a reason that says so (`result never sent to a model`, "
            "also in `replayability.json`, ADR-0306 r3b); "
            "a tool whose body made model/tool calls (a sub-agent tool) is served "
            "like a nested `record.tool` boundary and what it did is covered, never "
            "requested (ADR-0306 r3b), and an unservable record it wrote refuses "
            "nothing up front (`[COVERED by <tool>]` in `--dry-run`, ADR-0306 r3c); "
            "the seam patches "
            "`BaseTool.run`/`arun` and the class defining `_run`/`_arun` -- **not a "
            "LangChain extension point**, checked against `langchain-core` 1.8.3 and "
            "`langgraph` 1.2.23 only"
        ),
        streaming="— (tools are not streamed)",
        asynchronous="served (`ainvoke`/`arun`, async tools, `ToolNode` in an async graph)",
        status="experimental",
        evidence=(
            f"{_LC_OBSERVED}::test_capture_records_langchain_tools_that_were_not_wrapped",
            f"{_LC_OBSERVED}::test_a_forensic_capture_makes_an_unwrapped_tool_record_servable",
            f"{_LC_OBSERVED}::test_strict_replay_serves_recorded_unwrapped_tool_calls_and_never_runs_their_bodies",
            f"{_LC_OBSERVED}::test_an_unmatched_unwrapped_call_is_refused_strict_before_its_body_runs",
            f"{_LC_OBSERVED}::test_strict_replay_refuses_to_start_when_unwrapped_tool_results_were_not_recorded",
            f"{_LC_OBSERVED}::test_permissive_runs_unservable_unwrapped_tools_live_only_with_allow_unknown_mutation",
            f"{_LC_OBSERVED}::test_an_r2_observed_record_with_its_payload_is_served",
            f"{_LC_OBSERVED}::test_a_capsule_without_tool_records_refuses_strict_and_counts_permissive",
            f"{_LC_OBSERVED}::test_wrapped_and_unwrapped_tools_are_both_served_one_record_per_call",
            f"{_LC_OBSERVED}::test_an_allow_false_override_stops_an_unwrapped_tool_before_its_body_runs",
            f"{_LG_ADAPTER}::test_an_unwrapped_tool_in_an_adapter_capsule_is_served_strict",
            f"{_LC_MESSAGE}::test_strict_replay_serves_a_real_tool_message_and_never_runs_the_tool",
            f"{_LC_MESSAGE}::test_a_tool_message_with_a_non_json_artifact_is_not_servable_and_says_why",
            f"{_LC_OBSERVED}::test_a_default_level_capsule_is_served_from_the_model_request_echo",
            f"{_LC_OBSERVED}::test_an_echo_that_does_not_match_the_recorded_digest_is_never_served",
            f"{_ECHO_RECOVERY}::test_a_digest_mismatch_leaves_the_record_unservable",
            f"{_LC_NESTED}::test_strict_replay_serves_the_outer_tool_and_covers_the_sub_agent_calls",
            f"{_LC_NESTED}::test_a_default_level_capsule_serves_the_outer_tool_from_the_echo",
            f"{_LC_NESTED}::test_a_record_captured_before_nested_serving_is_served_without_a_recapture",
            f"{_LC_NESTED}::test_an_unmarked_inner_model_call_fails_closed",
            f"{_LC_NESTED}::test_an_unservable_inner_tool_inside_a_served_sub_agent_does_not_refuse",
            f"{_LC_NESTED}::test_an_unservable_inner_model_call_inside_a_served_sub_agent_does_not_refuse",
            f"{_LC_NESTED}::test_an_outer_call_that_may_run_live_covers_nothing_strict_refuses",
            f"{_LC_NESTED}::test_an_outer_call_run_live_makes_its_inner_calls_and_counts_them",
            f"{_LG_COMMAND}::test_strict_replay_serves_the_command_and_reaches_the_same_final_state",
            f"{_LG_COMMAND}::test_a_command_that_cannot_be_rebuilt_is_not_servable_and_says_why",
            f"{_LG_COMMAND}::test_a_default_level_command_is_digested_and_refused_with_the_recapture_hint",
            f"{_LAST_CALL}::test_strict_replay_refuses_and_names_the_last_call",
            f"{_LAST_CALL}::test_the_capture_time_summary_names_the_last_call_gap",
        ),
        servers=("langchain_core.tools.BaseTool",),
    ),
    SurfaceRow(
        surface=(
            "Pydantic AI function tool, through the NovaFabric tool capability "
            "(`novafabric.adapters.pydantic_ai.make_tool_capability`, ADR-0306 slice 3)"
        ),
        capture=(
            "one `transport: python` record per tool call (`pydantic_ai.tool` marker, the "
            "model's tool call id and the validated arguments); arguments and result kept "
            "only at the `forensic`/`air_gapped` capture level, digests otherwise"
        ),
        replay="served",
        replay_note=(
            "through the library's public `WrapperToolset` around each leaf toolset, before "
            "the tool body runs and after approval checks and `before_tool_execute` hooks; "
            "one-to-one by the model's tool call id (same name and arguments) or by name and "
            "canonical arguments; JSON-native results up to 1 MiB; a tool that raised "
            "(`ModelRetry` too) and a tool of a toolset other than `FunctionToolset` or the "
            "agent's own is recorded and refused; an unmatched or unservable call is refused "
            "(`--permissive` runs it live only if a ladder flag permits the class the "
            "capability declares); effects other than the returned value are not reproduced; "
            "durable execution is not covered; checked with `pydantic-ai-slim` 2.84.0 only, "
            "on `nova capture python …` capsules"
        ),
        streaming="served in `run_stream` (tools themselves are not streamed)",
        asynchronous="served (`async def` tools)",
        status="experimental",
        evidence=(
            f"{_PYDANTIC}::test_sync_and_async_tool_calls_are_served_and_their_bodies_never_run",
            f"{_PYDANTIC}::test_a_call_with_no_recorded_answer_is_refused_before_the_body_runs",
            f"{_PYDANTIC}::test_the_call_id_pairs_identical_calls",
            f"{_PYDANTIC}::test_two_toolsets_with_one_tool_name_do_not_answer_each_other",
            f"{_PYDANTIC}::test_permissive_runs_an_unmatched_tool_only_with_the_ladder",
            f"{_PYDANTIC}::test_a_call_that_cannot_be_served_is_recorded_and_refused",
            f"{_PYDANTIC}::test_record_tool_functions_keep_their_own_surface",
            f"{_PYDANTIC_PROBE}::test_only_the_leaf_seam_keeps_a_toolset_approval_check",
        ),
        servers=("pydantic_ai.toolsets.FunctionToolset",),
    ),
    SurfaceRow(
        surface="Pydantic AI tool of an agent **without** the tool capability",
        capture="no tool record; the model calls around it are recorded",
        replay="not intercepted",
        replay_note=(
            "runs **live**, except that `MCPToolset` calls reach "
            "`mcp.ClientSession.call_tool`, the MCP surface"
        ),
        streaming="—",
        asynchronous="—",
        status="not controlled",
        evidence=(f"{_PYDANTIC_PROBE}::test_mcp_tools_reach_the_mcp_client_session",),
    ),
    SurfaceRow(
        surface="MCP session set-up (server start, `initialize`, `list_tools`)",
        capture="not recorded as tool calls",
        replay="not intercepted",
        replay_note=(
            "runs **live**: the server is started and receives them, so a `faithful` "
            "verdict does not mean the server was not contacted"
        ),
        streaming="—",
        asynchronous="—",
        status="not controlled",
        evidence=(
            "e2e tests start a real in-memory MCP server during replay",
            "tests/replay/fidelity/test_fidelity_corpus.py"
            "::test_s15_replay_starts_the_mcp_server_but_sends_it_no_tool_call",
        ),
    ),
    SurfaceRow(
        surface=(
            "Undeclared functions the workload runs for a model (the result goes back "
            "as a tool message)"
        ),
        capture=(
            "the model's tool choice, and the result as the next request sent it back "
            "(`role: tool` message / Anthropic `tool_result` block)"
        ),
        replay="not intercepted",
        replay_note=(
            "runs **live** (named in `replay_contract.tool_calls_undeclared`, and the verdict is "
            "then never `faithful`, experimental); the result it sends back is compared with the "
            "recorded one (redacted digests, by `tool_call_id`): a difference is reported in "
            "`replay_contract.tool_result_echo` (report-only, experimental, ADR-0306 "
            "D10). The request carrying it is then a changed model request, which fails a "
            "strict replay unless `--allow-request-changes`; a capsule that kept no request "
            "messages (for the Responses API, one captured before `input` was "
            "recorded) reports `not_checked`"
        ),
        streaming="—",
        asynchronous="—",
        status="not controlled",
        evidence=(
            "tests/replay/test_undeclared_tools_are_not_faithful.py"
            "::test_a_tool_that_ran_live_is_named_and_never_faithful",
            f"{_ECHO}::test_the_echo_check_of_a_changed_tool_result_is_report_only",
            f"{_ECHO}::test_a_capsule_without_request_messages_reports_not_checked_never_matched",
            f"{_SLICE4}::test_the_echo_check_compares_anthropic_tool_results",
        ),
    ),
    SurfaceRow(
        surface=(
            "HTTP, shell, filesystem, framework-native tools "
            "(other than Google ADK tools through the tool plugin, OpenAI Agents "
            "function tools, LangChain tools, and Pydantic AI tools)"
        ),
        capture="network/file events, not tool records",
        replay="not intercepted",
        replay_note=(
            "runs **live**; IPv4/IPv6 `connect` calls made on Python sockets by the "
            "replayed Python process and "
            "of its Python children -- also those whose environment drops the replay's "
            "variables, such as MCP stdio servers -- are reported "
            "(`network_connections_live`, `network_observation_scope: python-process`), "
            "and in a strict replay any such connection past loopback **fails the replay** "
            "(divergence `unserved_network`; `--permissive` counts it in "
            "`network_connections_unserved`); files are not; child processes are counted and named "
            "(`child_processes_spawned`, `child_processes_argv0`), and one that is not "
            "observed (a non-Python program) is counted in `child_processes_unobserved` "
            "with `network_observation_coverage: partial` (ADR-0319); `--hermetic` "
            "(experimental, Linux, ADR-0322) blocks the network of the whole process "
            "tree instead (bubblewrap, or Landlock + seccomp where user namespaces are "
            "restricted); a `replay.yaml` `allow: false` override on one makes a strict "
            "replay refuse to start (`ToolOverrideUnenforceable`, exit 3)"
        ),
        streaming="—",
        asynchronous="—",
        status="not controlled",
        evidence=(
            f"{_CONTRACT}::test_s13_network_tool_refused_and_uncontrolled_transports_reported",
            f"{_CONTRACT}::test_s13_live_network_from_an_uncontrolled_tool_is_reported_not_blocked",
            f"{_OVERRIDES}::test_strict_replay_refuses_to_start_on_an_unenforceable_override",
            f"{_UNSERVED}::test_a_child_process_is_counted_and_named_with_a_warning",
            f"{_CHILDNET}::test_an_mcp_stdio_server_child_is_observed",
            f"{_CHILDNET}::"
            "test_a_non_python_child_is_counted_unobserved_and_the_count_is_a_lower_bound",
            f"{_HERMETIC}::test_hermetic_replay_reaches_no_host_service_from_any_process",
            f"{_UNSERVED_NET}::test_e2e_strict_replay_fails_on_an_unserved_non_loopback_connection",
            f"{_UNSERVED_NET}::test_e2e_permissive_replay_counts_it_and_does_not_diverge",
            f"{_UNSERVED_NET}::test_a_child_process_connection_is_unserved_network_too",
            f"{_HERMETIC}::test_landlock_replay_reaches_no_host_service_from_any_process",
        ),
    ),
)

_REPLAY_LABEL: dict[str, str] = {
    "served": "**Served**",
    "refused": "Refused",
    "not intercepted": "Not intercepted",
    "capture only": "Not intercepted",
}

BEGIN_MARKER = (
    "<!-- BEGIN GENERATED: replay-support-matrix "
    "(scripts/gen_replay_support_matrix.py) -->"
)
END_MARKER = "<!-- END GENERATED: replay-support-matrix -->"


def _evidence_cell(evidence: tuple[str, ...]) -> str:
    parts = []
    for item in evidence:
        if "::" in item:
            path, name = item.split("::", 1)
            parts.append(f"`{path.rsplit('/', 1)[-1]}::{name}`")
        else:
            parts.append(item)
    return "; ".join(parts)


def render_table() -> str:
    """The matrix as a Markdown table (deterministic)."""
    lines = [
        "| Provider / API surface | Capture | Mocked replay | Streaming | Async | Status "
        "| Evidence |",
        "|---|---|---|---|---|---|---|",
    ]
    for row in ROWS:
        replay = _REPLAY_LABEL[row.replay]
        if row.replay_note:
            replay += f" — {row.replay_note}"
        lines.append(
            f"| {row.surface} | {row.capture} | {replay} | {row.streaming} | "
            f"{row.asynchronous} | {row.status} | {_evidence_cell(row.evidence)} |"
        )
    return "\n".join(lines)


def render_block() -> str:
    """The generated block, markers included, as it appears in the docs page."""
    return f"{BEGIN_MARKER}\n\n{render_table()}\n\n{END_MARKER}"
