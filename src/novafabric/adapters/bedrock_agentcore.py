"""NovaFabric adapter for AWS Bedrock AgentCore and Bedrock Agents Classic.

The two services have separate ``boto3`` clients and :func:`wrap_client` takes either.
On a ``bedrock-agentcore`` client, ``invoke_agent_runtime()`` is captured (experimental,
see :mod:`novafabric.adapters._bedrock_agentcore_runtime`). The rest of this module is
about Bedrock Agents Classic, a ``bedrock-agent-runtime`` client: ``invoke_agent()`` is
intercepted and its ``completion`` EventStream is passed through unchanged while
each AgentCore trace part (every ``Trace`` kind: orchestration, pre-/post-
processing, routing, custom orchestration, guardrail, failure) is appended to
``bedrock-traces.jsonl`` — the body at the ``forensic`` capture level, a keyed digest
otherwise. The capsule is written on the shared adapter core and closes when the
stream ends, however it ends (``success`` / ``failure`` / ``partial``). A stream
that reports a ``failureTrace`` is a ``failure`` although it ends normally.

``boto3`` is an **optional** dependency.  :func:`wrap_client` raises
:class:`ImportError` at call time if not installed.
"""
from __future__ import annotations

import contextvars
import json
import os
from collections.abc import Callable, Iterator, Mapping
from functools import wraps
from pathlib import Path
from typing import Any

from novafabric.adapters._capsule import AdapterCapture, ReplayedRun, begin_capture
from novafabric.adapters._streaming import (
    ABANDONED,
    Closer,
    close_when_collected,
    guard_iterator,
    record_outcome,
)
from novafabric.capture._content_policy import allows_unkeyed_digests, key_failure_reason
from novafabric.capture._jsonable import json_default
from novafabric.capture._tool_codec import RESULT_DIGEST_MAX_BYTES, redact_for_digest
from novafabric.capture.content_digest import cached_digest_key, digest_key_id, keyed_digest
from novafabric.capture.hooks._fail_open import note_capture_failure
from novafabric.capture.record import _payloads_enabled
from novafabric.replay._deployed_agent import refuse_deployed_agent_call
from novafabric.replay._live_reach import note_live_reach

_FRAMEWORK = "bedrock-agentcore"
_TRACES_FILE = "bedrock-traces.jsonl"
#: ``Trace`` members in the ``bedrock-agent-runtime`` service model (2023-07-26).
_TRACE_KINDS = (
    "orchestrationTrace",
    "preProcessingTrace",
    "postProcessingTrace",
    "routingClassifierTrace",
    "customOrchestrationTrace",
    "guardrailTrace",
    "failureTrace",
)

#: Set while this adapter is producing a stream event, so a nested
#: ``invoke_agent`` records into the running capsule instead of opening a second.
_in_flight: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "novafabric_bedrock_in_flight", default=False
)


_DIGEST_DOMAIN = "bedrock.trace.v1"


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=json_default)


def _digest_fields(
    body: Any, *, noun: str = "trace", domain: str = _DIGEST_DOMAIN
) -> dict[str, str]:
    """What stands in for a trace *body* that is not kept.

    A keyed digest of the secret-redacted body and the key's id. A plain hash of a short
    body can be found by hashing guesses, so without a usable key there is no digest and
    ``digest_omitted`` says why. Redaction runs in the workload, so its input is bounded.
    """
    text = _canonical(body)
    if len(text.encode("utf-8", "surrogatepass")) > RESULT_DIGEST_MAX_BYTES:
        return {"digest_omitted": f"the {noun} is over the {RESULT_DIGEST_MAX_BYTES}-byte limit"}
    redacted = _canonical(redact_for_digest(json.loads(text)))
    try:
        key = cached_digest_key()
        digest = keyed_digest(key, redacted, domain=domain)
        return {"digest": f"hmac-sha256:{digest}", "digest_key_id": digest_key_id(key)}
    except Exception as exc:  # noqa: BLE001 -- the record is still written
        return {"digest_omitted": key_failure_reason(exc)}


def trace_records(event: Any, *, payloads: bool) -> list[dict[str, Any]]:
    """The ``bedrock-traces.jsonl`` records for one ``ResponseStream`` event.

    botocore yields ``{"trace": TracePart}``, and a ``TracePart`` carries the
    trace kinds under its own ``trace`` member. Each kind present becomes one
    record: identifiers and the event time always; the trace body itself only
    when the capture level keeps payloads (``forensic``/``air_gapped``,
    ADR-0066 Amendment 1), otherwise :func:`_digest_fields` — an orchestration trace
    holds the full model prompt. Records written before that carry a ``sha256:`` digest.
    """
    part = event.get("trace") if isinstance(event, Mapping) else None
    if not isinstance(part, Mapping):
        return []
    inner = part.get("trace")
    if not isinstance(inner, Mapping):
        return []
    records: list[dict[str, Any]] = []
    for kind in _TRACE_KINDS:
        if kind not in inner:
            continue
        record: dict[str, Any] = {
            "trace_type": kind,
            "agent_id": part.get("agentId"),
            "agent_alias_id": part.get("agentAliasId"),
            "agent_version": part.get("agentVersion"),
            "collaborator_name": part.get("collaboratorName"),
            "event_time": part.get("eventTime"),
        }
        if payloads:
            record[kind] = inner[kind]
        else:
            record.update(_digest_fields(inner[kind]))
        records.append(record)
    return records


class BedrockAgentFailureTrace(Exception):
    """The agent's stream reported a ``failureTrace``; never raised to the caller."""


def _failure_trace(event: Any) -> tuple[BedrockAgentFailureTrace, bool] | None:
    """The failure *event* reports and whether a collaborator's, or ``None``."""
    part = event.get("trace") if isinstance(event, Mapping) else None
    if not isinstance(part, Mapping):
        return None
    inner = part.get("trace")
    if not isinstance(inner, Mapping) or "failureTrace" not in inner:
        return None
    body = inner["failureTrace"]
    reason = body.get("failureReason") if isinstance(body, Mapping) else None
    return BedrockAgentFailureTrace(str(reason or "")), bool(part.get("collaboratorName"))


def _judged(stream: Iterator[Any], cap: AdapterCapture) -> Iterator[Any]:
    """Yield *stream* unchanged; fail the run when its traces say the agent failed.

    A collaborator's failure that an answer ``chunk`` follows was handled by the
    supervisor agent, so it alone does not fail the run.
    """
    unanswered: BedrockAgentFailureTrace | None = None
    for event in stream:
        try:
            found = _failure_trace(event)
            if found is None:
                if isinstance(event, Mapping) and "chunk" in event:
                    unanswered = None
            elif found[1]:
                unanswered = found[0]
            else:
                cap.fail(found[0])
        except Exception as exc:  # noqa: BLE001 -- capture must never block the workload
            note_capture_failure(_FRAMEWORK, "outcome", exc)
        yield event
    if unanswered is not None:
        cap.fail(unanswered)


def _recorded(stream: Iterator[Any], cap: AdapterCapture) -> Iterator[Any]:
    """Yield *stream* unchanged; append its trace parts to the capsule.

    A trace that cannot be written never reaches the caller as an error: it is
    logged, counted, and said in the capsule (``metadata.dropped_traces``, the
    number of events whose trace was not recorded).
    """
    # Under a content policy the writer gets the body and stores what the policy allows.
    payloads = _payloads_enabled(cap.writer) or not allows_unkeyed_digests(cap.writer)
    dropped = 0
    for event in stream:
        try:
            for record in trace_records(event, payloads=payloads):
                cap.writer.append_jsonl(_TRACES_FILE, record, content=_TRACE_KINDS)
                cap.extensions.setdefault("com.amazonaws.bedrock", {"traces_ref": _TRACES_FILE})
        except Exception as exc:  # noqa: BLE001 -- capture must never block the workload
            note_capture_failure(_FRAMEWORK, _TRACES_FILE, exc)
            dropped += 1
            cap.tags["dropped_traces"] = str(dropped)
        yield event


class _Completion:
    """The ``completion`` the caller reads. ``close()`` closes the service's stream too,
    as on the unwrapped one, also before the first read: a generator that never started
    runs none of its own code when it is closed."""

    def __init__(self, events: Iterator[Any], source: Any, closer: Closer) -> None:
        self._events = events
        self._source = source
        self._closer = closer

    def __iter__(self) -> Iterator[Any]:
        return self

    def __next__(self) -> Any:
        return next(self._events)

    def close(self) -> None:
        try:
            close = getattr(self._events, "close", None)
            if callable(close):
                close()
        finally:
            self._closer.close(partial=ABANDONED)  # nothing when the run already ended
            close = getattr(self._source, "close", None)
            if callable(close):
                close()


def _refused_in_replay(run: ReplayedRun, operation: str) -> Exception:
    """The error to raise for a deployed-agent call in a replayed process.

    The run is reported to the replay as failed; nothing reaches the service.
    """
    error = refuse_deployed_agent_call(operation)
    run.fail(error)
    run.finish()
    return error

#: The operations of the ``bedrock-agentcore`` and ``bedrock-agent-runtime`` clients that
#: only return what the service holds. A re-run sends these and names them. Every other
#: call is refused, an operation a service adds later too, as it may pay, delete, stop or
#: start something. Not listed although named ``get_``: those that hand out a key or token.
_READS = frozenset({
    "check_ingested_document_acl",
    "get_ab_test",
    "get_agent_card",
    "get_agent_insight",
    "get_agent_memory",
    "get_batch_evaluation",
    "get_browser_session",
    "get_code_interpreter_session",
    "get_dataset_generation",
    "get_document_content",
    "get_event",
    "get_execution_flow_snapshot",
    "get_flow_execution",
    "get_ingested_document_acl",
    "get_invocation_step",
    "get_memory_record",
    "get_payment_instrument",
    "get_payment_instrument_balance",
    "get_payment_intent",
    "get_payment_session",
    "get_recommendation",
    "get_session",
    "list_ab_tests",
    "list_actors",
    "list_agent_insights",
    "list_batch_evaluations",
    "list_browser_sessions",
    "list_code_interpreter_sessions",
    "list_dataset_generations",
    "list_events",
    "list_flow_execution_events",
    "list_flow_executions",
    "list_invocation_steps",
    "list_invocations",
    "list_memory_extraction_jobs",
    "list_memory_records",
    "list_payment_instruments",
    "list_payment_sessions",
    "list_recommendations",
    "list_sessions",
    "list_tags_for_resource",
    "retrieve",
    "retrieve_memory_records",
    "search_registry_records",
})

#: Client methods that send nothing to the service.
_SENDS_NOTHING = frozenset({"can_paginate", "close"})

_NOT_A_READ = "is not a known read, so a replay does not send it"


def _named_when_called(operation: str, found: Callable[..., Any]) -> Callable[..., Any]:
    """The read *found*, named in the replay output when the re-run calls it: it reaches
    the service, as replay holds no answer for it."""

    @wraps(found)
    def called(*args: Any, **kwargs: Any) -> Any:
        note_live_reach(f"Bedrock {operation}")
        return found(*args, **kwargs)

    return called


def _paginators_of_reads(get_paginator: Callable[..., Any]) -> Callable[..., Any]:
    """``get_paginator`` in a re-run: a paginator sends its operation, so only a read's."""

    def paginator(operation_name: str) -> Any:
        if operation_name not in _READS:
            raise refuse_deployed_agent_call(operation_name, because=_NOT_A_READ)
        note_live_reach(f"Bedrock {operation_name}")
        return get_paginator(operation_name)

    return paginator


class _WrappedBedrockClient:
    """Thin wrapper around a boto3 bedrock-agent-runtime client."""

    def __init__(self, inner: Any, data_dir: Path) -> None:
        self._inner = inner
        self._data_dir = data_dir

    def invoke_agent(self, **kwargs: Any) -> dict[str, Any]:
        """``invoke_agent`` with the run captured until its completion stream ends.

        The capsule closes where the run really ends: the stream exhausted
        (``success``, or ``failure`` when it reported a ``failureTrace``),
        raising (``failure``, the error still propagates), or closed, abandoned or
        garbage-collected unread (``partial``). The input text is never copied into
        the manifest. In a process that a mocked or intervention replay re-runs, the
        agent is not invoked: the call raises ``ReplayUnsupportedSurfaceError``.
        """
        if _in_flight.get():
            nested: dict[str, Any] = self._inner.invoke_agent(**kwargs)
            return nested
        agent_id = str(kwargs.get("agentId", "agent"))
        cap = begin_capture(framework=_FRAMEWORK, run_name=agent_id, data_dir=self._data_dir)
        if isinstance(cap, ReplayedRun):
            raise _refused_in_replay(cap, "invoke_agent")
        # An unusable capsule store runs uncaptured.
        if not isinstance(cap, AdapterCapture):
            uncaptured: dict[str, Any] = self._inner.invoke_agent(**kwargs)
            return uncaptured
        cap.tags["agent_id"] = str(kwargs.get("agentId", ""))
        cap.tags["agent_alias_id"] = str(kwargs.get("agentAliasId", ""))
        try:
            response: dict[str, Any] = self._inner.invoke_agent(**kwargs)
        except BaseException as exc:
            record_outcome(cap, exc)
            cap.finish()
            raise
        closer = Closer(cap)
        stream = response.get("completion")
        events: Iterator[Any] = iter(stream if stream is not None else ())
        guarded = guard_iterator(_judged(_recorded(events, cap), cap), closer, _in_flight)
        completion = _Completion(guarded, stream, closer)
        close_when_collected(completion, closer)
        return {**response, "completion": completion}

    def __getattr__(self, name: str) -> Any:
        found = getattr(self._inner, name)
        if name != "invoke_agent_runtime":
            if not os.environ.get("NOVAFABRIC_REPLAY_MODE") or not callable(found):
                return found
            if name in _SENDS_NOTHING:
                return found
            if name in _READS:
                return _named_when_called(name, found)
            if name == "get_paginator":
                return _paginators_of_reads(found)
            return _refusing(name)
        from novafabric.adapters._bedrock_agentcore_runtime import invoke_agent_runtime

        def captured(**kwargs: Any) -> dict[str, Any]:
            return invoke_agent_runtime(found, self._data_dir, kwargs)

        return captured


def _refusing(operation: str) -> Callable[..., Any]:
    """Stands in for *operation* in a process a replay re-ran."""

    def refused(*_args: Any, **_kwargs: Any) -> Any:
        raise refuse_deployed_agent_call(operation, because=_NOT_A_READ)

    return refused


def wrap_client(client: Any, data_dir: Path | None = None) -> _WrappedBedrockClient:
    """Wrap a boto3 Bedrock client for NovaFabric capture.

    Args:
        client: A ``boto3.client('bedrock-agentcore')`` instance (AgentCore,
            experimental) or a ``boto3.client('bedrock-agent-runtime')`` instance
            (Bedrock Agents Classic).
        data_dir: Base directory for capsules.

    Returns:
        Wrapped client with the same interface.

    Raises:
        ImportError: If ``boto3`` is not installed.

    Usage::

        import boto3
        from novafabric.adapters.bedrock_agentcore import wrap_client
        client = wrap_client(boto3.client("bedrock-agent-runtime", region_name="us-east-1"))
        response = client.invoke_agent(agentId="...", agentAliasId="...",
                                       sessionId="...", inputText="hello")
        for event in response["completion"]:
            if "chunk" in event:
                print(event["chunk"]["bytes"].decode())
    """
    try:
        import boto3  # noqa: F401
    except ImportError:
        raise ImportError(
            "boto3 is not installed. "
            "Install it with: pip install 'novafabric[bedrock-agentcore]'"
        )

    from novafabric._paths import adapter_default_runs_dir

    resolved = data_dir or adapter_default_runs_dir()
    return _WrappedBedrockClient(client, resolved)
