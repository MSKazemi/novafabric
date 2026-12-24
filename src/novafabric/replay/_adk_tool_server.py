"""Serves Google ADK tool calls in a mocked replay (ADR-0306 slice 3, experimental).

Registered by ``MockToolDispatcher.install`` as the handler of
``adapters._adk_tool_seam``, so the NovaFabric ADK tool plugin asks it *before*
ADK runs the tool. The ADR-0300 contract applies unchanged:

* one-to-one matching, by the model's ``function_call_id`` when the replayed
  call carries the recorded one with the same name **and** the same arguments,
  else by name + after-redaction argument digest, earliest record first;
* an unmatched or unservable call is refused before the tool runs (fail closed);
  ``--permissive`` runs it live only when the operator's ladder flag permits the
  mutation class declared in the plugin (the workload's code, never the capsule);
* ``replay.yaml`` ``tool_overrides`` are applied through
  ``_policy.decide_intercepted`` -- the same decision as ``record.tool`` and MCP.

ADK wraps any exception a plugin callback raises in ``RuntimeError``
(``google/adk/plugins/plugin_manager.py:316-322``); the divergence is written to
the event log *before* the raise, so the replay is a failure even when the
workload swallows it.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from typing import Any

from novafabric.adapters._adk_tool_seam import FUNCTION_CALL_ID_EXT, AdkToolCall
from novafabric.capture import _tool_codec
from novafabric.replay._contract import (
    TOOL_SURFACE_ADK,
    ReplayEventLog,
    ToolCallMatcher,
    ToolMatch,
    is_unserved_failure,
    normalized_arg_hash,
    not_servable_reason,
    record_arguments_digest,
    upgrade_legacy_seam_record,
)
from novafabric.replay._errors import (
    ReplayDivergenceError,
    ReplayToolRecordNotServableError,
    ReplayToolUnmatchedError,
)
from novafabric.replay._policy import decide_intercepted
from novafabric.replay._tool_call_outcomes import AFTER_DIVERGENCE

#: Served in place of a recorded ``None``: ADK would have turned ``None`` into
#: exactly this function response (``_caller.py`` ``_normalize_tool_result``),
#: and a plugin answer of ``None`` means "run the tool".
_NONE_RESPONSE: dict[str, Any] = {"result": None}


#: ``_echo_recovery.SOURCE_EXT``: where a served record's result came from.
_RESULT_SOURCE_EXT = "io.novafabric.result_source"


class RecordNotDecodable(Exception):
    """A matched, servable record whose value a server cannot rebuild."""


def _function_call_id(record: dict[str, Any], ext_key: str = FUNCTION_CALL_ID_EXT) -> str | None:
    ext = record.get("extensions")
    value = ext.get(ext_key) if isinstance(ext, dict) else None
    return value if isinstance(value, str) and value else None


class AdkToolServer:
    """The ADK-surface replay server: one matcher, ADK records only.

    Subclassed by the OpenAI Agents server (``_oai_tool_server``), which
    overrides the class attributes and :meth:`_answer`.
    """

    #: Read by ``AdkToolHook.install``: a capture sink never displaces it.
    serves_replay = True
    #: The intercepted surface this server answers for.
    SURFACE = TOOL_SURFACE_ADK
    #: Extension holding the recorded function-call id.
    CALL_ID_EXT = FUNCTION_CALL_ID_EXT
    #: How the tool is named in refusals.
    SUBJECT = "the ADK tool"
    FAILURE_SERVED_REASON = "the record is a failure, and ADK tool failures are not served"

    def __init__(
        self,
        records: list[dict[str, Any]],
        *,
        divergence_policy: str,
        events: ReplayEventLog,
        permitted: frozenset[str],
        overrides: dict[str, bool] | None = None,
        on_served: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        # A record an earlier capture marked not servable for nesting alone (or,
        # LangChain, for round 2's "not wrapped"), its value kept, is served as
        # current capture would have marked it (ADR-0306 r3b/r3c).
        records = [upgrade_legacy_seam_record(r) for r in records]
        counts = Counter(_function_call_id(r, self.CALL_ID_EXT) for r in records)
        #: unique recorded function_call_id -> (tool name, argument digest).
        self._by_call_id: dict[str, tuple[Any, str]] = {}
        #: id(matcher view) -> the record as stored in the capsule.
        self._originals: dict[int, dict[str, Any]] = {}
        views: list[dict[str, Any]] = []
        for record in records:
            view = dict(record)
            call_id = _function_call_id(record, self.CALL_ID_EXT)
            if call_id is not None and counts[call_id] == 1:
                # The matcher's id tier compares ``tool_call_id``; an ambiguous
                # (repeated) function_call_id is left out of it.
                view["tool_call_id"] = call_id
                self._by_call_id[call_id] = (
                    record.get("tool_name"), record_arguments_digest(record)
                )
            views.append(view)
            self._originals[id(view)] = record
        self._matcher = ToolCallMatcher(views)
        self._policy = divergence_policy
        self._events = events
        self._permitted = permitted
        self._overrides = dict(overrides or {})
        #: Called with each served record (as stored in the capsule) before its
        #: value is returned, so the records nested inside it are covered
        #: (ADR-0306 slice 4; LangChain since r3b).
        self._on_served = on_served

    def cover(self, boundary_ids: set[str]) -> list[dict[str, Any]]:
        """Consume, without serving, every unconsumed record written inside one
        of *boundary_ids*; return them as stored in the capsule (the matcher
        holds views whose ``tool_call_id`` may be the model's call id)."""
        return [self._originals.get(id(v), v) for v in self._matcher.cover(boundary_ids)]

    # ── handler protocol (adapters._adk_tool_seam.AdkToolHandler) ────────────

    def before(self, call: AdkToolCall) -> Any:
        """The value to answer *call* with, ``None`` to run the tool live; raises
        to refuse."""
        override = self._overrides.get(call.tool_name)
        if override is True and call.mutation_class in self._permitted:
            # ADR-0306 D8: `allow: true` plus the operator's ladder flag --
            # re-execute; a matching record is consumed, never served.
            consumed = call.not_canonical is None and self._match(call).record is not None
            self._events.emit(
                "tool_live", tool_name=call.tool_name, surface=self.SURFACE,
                mutation_class=call.mutation_class, override="allow", consumed=consumed,
            )
            return None
        if call.not_canonical is not None:
            return self._diverge(
                call, ReplayToolRecordNotServableError, None,
                "cannot be matched", call.not_canonical, consumed=False,
            )
        match = self._match(call)
        if match.record is None:
            return self._diverge(
                call, ReplayToolUnmatchedError, call.digest,
                "has no unconsumed recorded result", str(match.reason),
            )
        record = self._originals.get(id(match.record), match.record)
        reason = not_servable_reason(record)
        if reason is None and is_unserved_failure(record):
            reason = self.FAILURE_SERVED_REASON
        if reason is not None:
            return self._diverge(
                call, ReplayToolRecordNotServableError, call.digest,
                "matched a recorded call that cannot be served", reason, consumed=True,
            )
        try:
            value = self._decode(record, call)
        except RecordNotDecodable as exc:
            return self._diverge(
                call, ReplayToolRecordNotServableError, call.digest,
                "matched a recorded call that cannot be served", str(exc), consumed=True,
            )
        ext = record.get("extensions")
        source = ext.get(_RESULT_SOURCE_EXT) if isinstance(ext, dict) else None
        self._events.emit(
            "tool_mocked",
            tool_name=call.tool_name,
            record_id=record.get("tool_call_id"),
            how=match.how,
            surface=self.SURFACE,
            # ADR-0306 r3: e.g. `model-request-echo` for a recovered result.
            **({"source": source} if isinstance(source, str) else {}),
        )
        if self._on_served is not None:
            self._on_served(record)
        return self._answer(value)

    def _decode(self, record: dict[str, Any], call: AdkToolCall) -> Any:
        """The value to serve for a servable *record*; raises
        :class:`RecordNotDecodable` to refuse it (a subclass hook)."""
        _ok, value = _tool_codec.decode_result(record)
        return value

    def _answer(self, value: Any) -> Any:
        """What the seam hands back for a served *value* (non-``None`` = served)."""
        return _NONE_RESPONSE.copy() if value is None else value

    def after(self, tool_context: Any, result: Any) -> None:
        return None

    def on_error(self, tool_context: Any, error: BaseException) -> None:
        return None

    # ── internals ────────────────────────────────────────────────────────────

    def _match(self, call: AdkToolCall) -> ToolMatch:
        digest = self._matcher.digest(call.arguments)
        call_id = call.function_call_id
        # The id tier only when the recorded call with that id has the same name
        # and the same arguments: an id never serves an answer to other arguments.
        use_id = (
            call_id
            if call_id is not None and self._by_call_id.get(call_id) == (call.tool_name, digest)
            else None
        )
        return self._matcher.match_digest(
            use_id, call.tool_name, digest,
            holds_secret=normalized_arg_hash(call.arguments) != digest,
        )

    def _diverge(
        self, call: AdkToolCall, error_cls: type[ReplayDivergenceError], digest: str | None,
        what: str, reason: str, **extra: Any,
    ) -> Any:
        from novafabric.replay._dispatcher import (
            _divergence_outcome,
            _override_label,
            _report_divergence,
        )

        override = self._overrides.get(call.tool_name)
        permitted = call.mutation_class in self._permitted
        live = decide_intercepted(
            override=override, servable_match=False, permitted=permitted,
            permissive=self._policy == "warn",
        ) == "live"
        outcome = _divergence_outcome(
            live=live, policy=self._policy, override=override,
            gating=call.mutation_class, permitted=permitted, subject=self.SUBJECT,
        )
        label = _override_label(override)
        if label is not None:
            extra["override"] = label
        error = error_cls(
            f"{self.SURFACE}({call.tool_name!r}) {what}: {reason}; {outcome}",
            tool_name=call.tool_name,
            arguments_hash=digest,
            reason=reason,
            surface=self.SURFACE,
            mutation_class=call.mutation_class,
            **extra,
        )
        _report_divergence(self._events, self._policy, error)  # raises under ``fail``
        if live:
            self._events.emit(
                "tool_live", tool_name=call.tool_name, surface=self.SURFACE,
                mutation_class=call.mutation_class, **{AFTER_DIVERGENCE: True},
            )
            return None
        self._events.emit(
            "tool_refused", tool_name=call.tool_name, surface=self.SURFACE,
            mutation_class=call.mutation_class, **{AFTER_DIVERGENCE: True},
            **({"override": label} if label is not None else {}),
        )
        raise error
