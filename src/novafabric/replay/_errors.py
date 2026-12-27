"""Named failures of a mocked replay (ADR-0300).

Raised *inside* the replayed process by the replay dispatchers when the run leaves
the recorded path. Under the default ``fail`` divergence policy they stop the call
that diverged instead of letting it reach the network or a live tool; the engine
then marks the replay ``failure`` from the dispatcher's event log, so a workload
that catches the exception still cannot turn the replay into a success.
"""

from __future__ import annotations

from typing import Any

from novafabric._command_line import nova_command
from novafabric._oneline import visible


class ReplayDivergenceError(Exception):
    """The replayed run did something the capsule has no recorded answer for."""

    #: Stable machine-readable divergence kind (also written to the event log).
    kind = "divergence"

    def __init__(self, message: str, **details: Any) -> None:
        super().__init__(message)
        self.details = details

    def as_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "message": str(self), **self.details}


class ReplayQueueExhaustedError(ReplayDivergenceError):
    """A model call was made after every recorded response for it was served.

    ``details`` carries ``provider``, ``call_index`` (0-based, per provider) and
    ``recorded_queue_length``.
    """

    kind = "model_queue_exhausted"


class ReplayProviderMismatchError(ReplayQueueExhaustedError):
    """A call to a provider with no recorded response left while another provider
    still had unconsumed recorded responses."""

    kind = "provider_mismatch"


class ReplayOrderMismatchError(ReplayDivergenceError):
    """Calls reached the providers in a different order than they were recorded."""

    kind = "order_mismatch"


class ReplayUnsupportedSurfaceError(ReplayDivergenceError):
    """A model API surface mocked replay does not serve (async, streaming,
    Responses API, ...). Strict replay refuses it rather than let it go live."""

    kind = "unsupported_surface"


class ReplayRecordMalformedError(ReplayDivergenceError):
    """A recorded response cannot be rebuilt faithfully (e.g. a tool-call entry
    without a ``name``)."""

    kind = "malformed_recorded_response"


class ReplayWireRequestMismatchError(ReplayDivergenceError):
    """A request to a registry model host differs from the generic-wire record at the
    head of its queue (ADR-0324 D3): another method, ``gen_ai.system``, path, or
    canonical query/body. Strict replay refuses it; nothing reaches the network."""

    kind = "wire_request_mismatch"


class ReplayUnrecordedModelCallError(ReplayDivergenceError):
    """A model request the capsule holds no answer for (``_unrecorded_model_call``).
    Refused before it is sent; under ``--permissive`` it is reported and sent."""

    kind = "unrecorded_model_call"


class ReplayUnhookedLibraryError(ReplayDivergenceError):
    """The workload imported an HTTP library that was not importable when the replay
    installed its hooks, so nothing of it is intercepted. Its import is refused; under
    ``--permissive`` it is reported and allowed. ``details`` carries ``library``."""

    kind = "unhooked_library"


class ReplayHubLookupUnservedError(ReplayDivergenceError):
    """A lookup of a model on the Hugging Face Hub (``GET https://huggingface.co/api/models/<id>``)
    in a replay of a capsule that recorded Hugging Face model calls. The capsule holds no
    answer for it (capture records model calls, not Hub lookups), so a strict replay refuses
    it instead of opening a connection (``_hub_lookup``)."""

    kind = "hub_lookup_unserved"


class ReplayStreamMismatchError(ReplayDivergenceError):
    """A call asks for a stream where the recorded call returned a response, or the
    reverse. Serving it would hand the workload something capture never received."""

    kind = "stream_mismatch"


class ReplayModelRequestMismatchError(ReplayDivergenceError):
    """The replayed call sends another model or other messages than the recorded
    one. Reported, never raised: the recorded response is still served, and the
    run fails at its end (strict) -- refusing the call would turn every wrong
    report into a crash of the workload."""

    kind = "model_request_mismatch"


class ReplayToolUnmatchedError(ReplayDivergenceError):
    """A tool call on an intercepted surface had no unconsumed recorded result.

    Strict replay refuses it: the live tool is never executed.
    """

    kind = "tool_call_unmatched"


class AdapterRunCountMismatchError(ReplayDivergenceError):
    """A re-run adapter process started more framework-adapter runs than the
    capsule recorded (ADR-0306 Q7): the extra run's calls were never recorded.

    Raised in the replayed process by
    :func:`novafabric.capture.process_invocation.begin_adapter_run` under the
    default fail-closed policy; the engine also reports it when the process
    made fewer runs than recorded.
    """

    kind = "adapter_run_count_mismatch"


class ReplayRecordedToolError(Exception):
    """The recorded tool call itself failed; replay re-raises that failure.

    Not a divergence: it is the faithful replay of a recorded error.
    """

    def __init__(self, error_type: str, message: str) -> None:
        super().__init__(f"{error_type}: {message}" if error_type else message)
        self.error_type = error_type


class CapsuleSealError(Exception):
    """The capsule's seal does not verify, or a removed one cannot be ruled out (ADR-0332).

    Raised before anything is spawned or served. The engine records it as
    ``status: aborted`` with ``error.type: CapsuleSealInvalid``.
    """

    #: Stable ``error.type`` written to ``replay_result.yaml``.
    error_type = "CapsuleSealInvalid"

    def __init__(self, capsule_dir: object, reason: str, detail: str = "") -> None:
        problem = (
            "it could not be checked whether the capsule's seal was removed"
            if reason == "seal_config_unusable"
            else "the capsule's seal does not verify"
        )
        super().__init__(
            f"{problem} (reason: {reason}"
            + (f"; {detail}" if detail else "")
            + "); nothing was replayed -- run "
            + f"`{nova_command('nova verify', str(capsule_dir))}` for the details"
        )
        self.reason = reason

    def as_error(self) -> dict[str, Any]:
        return {"type": self.error_type, "message": str(self)}


class ReplayContentWithheldError(Exception):
    """A replay refused to start: the capsule does not store the content of calls
    the replay would have to answer, because the run's content policy withheld it.

    There is nothing to serve and nothing to compare with, so neither
    ``--permissive`` nor intervention mode lifts the refusal. Not a divergence:
    nothing was re-run. ``nova replay`` exits 1 (also under ``--dry-run``).
    """

    error_type = "ReplayContentWithheld"

    def __init__(self, model_calls: int, tool_calls: int) -> None:
        self.model_calls = model_calls
        self.tool_calls = tool_calls
        counted = " and ".join(
            f"{count} {kind} call(s)"
            for count, kind in ((model_calls, "model"), (tool_calls, "tool"))
            if count
        )
        super().__init__(
            f"the capsule does not store the content of {counted}, so they cannot be "
            "replayed; nothing was run. --permissive does not lift this, and neither "
            "does intervention mode."
        )

    def as_error(self) -> dict[str, str]:
        return {"type": self.error_type, "message": str(self)}


class UnknownReplayModeError(ValueError):
    """The flags name a mode the engine does not have. Raised before the capsule is read."""

    def __init__(self, mode: object) -> None:
        super().__init__(f"unknown replay mode: {mode!r}")


class CapsuleNotReplayableError(Exception):
    """The capsule records no command a replay could re-run.

    Not a divergence: nothing was re-run. Raised *before* anything is spawned by
    :func:`novafabric.replay._replayability.require_reexecutable_command` for a
    capsule captured inside a framework call (``capture_mode: sdk-decorator``,
    whose ``command`` is a ``@framework:name`` label), imported from
    OpenTelemetry spans (``otel-import``), or with an empty ``command``. The
    engine records it as ``status: aborted`` with ``error.type:
    CapsuleNotReplayable``.
    """

    #: Stable ``error.type`` written to ``replay_result.yaml``.
    error_type = "CapsuleNotReplayable"

    def __init__(
        self,
        message: str,
        *,
        capture_mode: str | None,
        command: list[str],
        guard: str | None = None,
    ) -> None:
        super().__init__(message)
        self.capture_mode = capture_mode
        self.command = command
        #: ADR-0306 Q7: the process-invocation guard that refused an adapter
        #: capsule that records one; ``None`` when it records none at all.
        self.guard = guard

    def as_error(self) -> dict[str, str]:
        error = {"type": self.error_type, "message": str(self)}
        if self.guard is not None:
            error["guard"] = self.guard
        return error


class ModelSurfaceNotServableError(Exception):
    """A strict mocked replay refused to start: the capsule records model calls
    mocked replay cannot serve (ADR-0319) -- a call no row of
    ``_servability.SERVED_SURFACES`` serves, typically one whose response was never
    recorded (wire responses switched off, an older capsule, a binary, non-UTF-8 or
    over-cap body, a client the wire layer does not read). Run anyway, each would
    reach the network under a "mocked" label.

    Not a divergence: nothing was re-run. Raised *before* anything is spawned;
    the engine records it as ``status: aborted`` with ``error.type:
    ModelSurfaceNotServable``; ``nova replay`` exits 1 (also under
    ``--dry-run``). Under ``--permissive`` the replay starts instead and reports
    a ``model_surface_not_servable`` divergence (a warning) and the counters
    ``model_calls_not_servable`` / ``replay_contract.model_calls_not_servable_by_system``.
    """

    #: Stable ``error.type`` written to ``replay_result.yaml``.
    error_type = "ModelSurfaceNotServable"
    #: Divergence kind reported instead under ``--permissive``.
    kind = "model_surface_not_servable"

    def __init__(
        self, by_system: dict[str, dict[str, Any]],
        refused: dict[str, int] | None = None,
        content_withheld: int = 0,
    ) -> None:
        self.by_system = {k: dict(v) for k, v in by_system.items()}
        super().__init__(self.describe(self.by_system, refused, content_withheld))

    @property
    def count(self) -> int:
        return sum(int(v.get("count", 0)) for v in self.by_system.values())

    @staticmethod
    def describe(
        by_system: dict[str, dict[str, Any]], refused: dict[str, int] | None = None,
        content_withheld: int = 0,
    ) -> str:
        from novafabric.replay._servability import (
            describe_by_system,
            describe_content_withheld,
            describe_refused,
        )

        total = sum(int(v.get("count", 0)) for v in by_system.values())
        causes = []
        if not refused or total > sum(refused.values()):
            causes.append("no recorded response on a surface replay serves")
        if refused:
            causes.append(describe_refused(refused))
        return (
            f"the capsule records {total} model call{'s' if total != 1 else ''} "
            f"mocked replay cannot serve -- {describe_by_system(by_system)} -- "
            f"({'; or '.join(causes)}); "
            f"{describe_content_withheld(content_withheld, total)}replayed, "
            f"{'they' if total != 1 else 'it'} would not be served from the capsule "
            "(a call replay intercepts gets no reply from it; one it does not "
            "intercept reaches its server unless --hermetic blocks it). A strict replay "
            f"refuses to start{', so nothing ran live' if content_withheld > 0 else ''}; "
            "pass --permissive to run it anyway and report "
            f"{'them' if total != 1 else 'it'} (ADR-0319)"
        )

    def as_error(self) -> dict[str, Any]:
        return {
            "type": self.error_type,
            "message": str(self),
            "model_calls_not_servable_by_system": {
                k: dict(v) for k, v in self.by_system.items()
            },
        }


class ToolSurfaceNotServedError(Exception):
    """A strict mocked replay refused to start: the capsule records tool calls
    of LangChain tools the workload did not pass through ``wrap_tools``
    (recorded by the seam's observer) whose results mocked replay cannot serve
    -- most often because payload capture was off, so no result was kept.

    Observed records that *can* be served are served by default (ADR-0306 r3
    amendment); this refusal names the rest up front instead of failing at the
    first such call. It is the tool-side twin of
    :class:`ModelSurfaceNotServableError`: raised *before* anything is spawned,
    recorded as ``status: aborted`` with ``error.type: ToolSurfaceNotServed``;
    ``nova replay`` exits 1 (also under ``--dry-run``). Under ``--permissive``
    the replay starts and reports a ``tool_surface_not_served`` divergence (a
    warning); each such call is refused before its body runs unless
    ``--allow-unknown-mutation`` lets it run live (counted in
    ``tool_calls_live``).
    """

    error_type = "ToolSurfaceNotServed"
    kind = "tool_surface_not_served"

    def __init__(self, by_surface: dict[str, dict[str, Any]]) -> None:
        self.by_surface = {k: dict(v) for k, v in by_surface.items()}
        super().__init__(self.describe(self.by_surface))

    @property
    def count(self) -> int:
        return sum(int(v.get("count", 0)) for v in self.by_surface.values())

    @staticmethod
    def describe(by_surface: dict[str, dict[str, Any]]) -> str:
        from novafabric.replay._contract import describe_not_served

        total = sum(int(v.get("count", 0)) for v in by_surface.values())
        many = total != 1
        reasons: list[str] = []
        for entry in by_surface.values():
            for reason in entry.get("reasons") or []:
                if reason not in reasons:
                    reasons.append(str(reason))
        why = f" (why: {'; '.join(reasons)})" if reasons else ""
        return (
            f"the capsule records {total} tool call{'s' if many else ''} mocked replay "
            f"cannot serve -- {describe_not_served(by_surface)}{why}. A strict replay "
            "refuses to start: capture again -- with NOVA_CAPTURE_LEVEL=forensic when "
            "the result was not kept -- to have "
            f"{'them' if many else 'it'} served, or pass --permissive "
            "--allow-unknown-mutation to run "
            f"{'them' if many else 'it'} live, each counted in tool_calls_live "
            "(ADR-0306 r3 amendment)"
        )

    def as_error(self) -> dict[str, Any]:
        return {
            "type": self.error_type,
            "message": str(self),
            "tool_calls_not_served_by_surface": {
                k: dict(v) for k, v in self.by_surface.items()
            },
        }


class ReplayRecordedErrorUnreconstructableError(ReplayDivergenceError):
    """A recorded model call failed, and mocked replay cannot raise that failure
    faithfully: the exception class is not on the per-SDK allow-list, its HTTP
    status or body was not recorded, or the capsule predates recorded error
    details. Strict replay refuses the call rather than raise a different error
    or hand it another call's response.

    ``details`` carries ``provider``, ``call_index``, ``model_call_id``,
    ``error_type`` and ``reason``.
    """

    kind = "recorded_error_unreconstructable"


class ReplayRecordedModelError(Exception):
    """Permissive stand-in for a recorded model error replay could not rebuild.

    Raised only under ``--permissive`` after the divergence is recorded: the
    recorded call failed, so the replayed call fails too, with the recorded type
    and message -- but not as the SDK's own exception class.
    """

    def __init__(self, error_type: str, message: str) -> None:
        super().__init__(f"{error_type}: {message}" if error_type else message)
        self.error_type = error_type


class ReplayUndeclaredToolError(ReplayDivergenceError):
    """A recorded model reply asked for a tool the capsule holds no result for,
    and the replay was run with ``--refuse-undeclared``.

    The function is an undeclared one (not ``record.tool``, MCP or a framework
    tool replay serves), so replay would run it live. The refusal is raised when
    the reply is served, before the workload receives the call, so the function
    never runs. The engine records the replay as ``status: aborted`` with
    ``error.type: UndeclaredToolRefused``; ``nova replay`` exits :attr:`exit_code`.
    Without the flag nothing changes: the function runs live, as before.
    """

    kind = "undeclared_tool_refused"
    #: Stable ``error.type`` written to ``replay_result.yaml``.
    error_type = "UndeclaredToolRefused"
    #: ``nova replay`` exit status for this refusal.
    exit_code = 2


class ReplayToolRecordNotServableError(ReplayDivergenceError):
    """A ``record.tool`` call matched a recorded call whose result cannot be
    served faithfully (ADR-0306 D7): payloads were not recorded, the result was
    not JSON-native or over the size cap, an argument was not JSON-representable,
    or the boundary wrote nested model/tool records. Strict replay refuses the
    call before the function body runs.

    ``details`` carries ``tool_name``, ``arguments_hash`` (never the values),
    ``surface``, ``reason`` and ``consumed`` (whether a record was consumed).
    Counted as a *tool* divergence (``tool_calls_unmatched``), never as a model
    one.
    """

    kind = "tool_result_not_servable"


#: The end of the intervention refusal, for a command that has no ``--permissive`` to cut.
INTERVENTION_PERMISSIVE_ADVICE = "; pass --permissive to run it anyway and report this"


class ReplayOverrideUnenforceableError(Exception):
    """A strict mocked replay refused to start: a ``replay.yaml`` ``allow: false``
    override names a tool the capsule recorded on a transport replay cannot
    intercept (not MCP ``tools/call``, not ``record.tool``), so replay could not
    stop it running live (ADR-0306 D8, owner decision Q5 2026-10-09).

    Not a divergence: nothing was re-run. The engine records it as ``status:
    aborted`` with ``error.type: ToolOverrideUnenforceable``; ``nova replay``
    exits :attr:`exit_code`. Under ``--permissive`` the replay starts instead
    and reports an ``override_unenforceable`` divergence (a warning).
    """

    #: Stable ``error.type`` written to ``replay_result.yaml``.
    error_type = "ToolOverrideUnenforceable"
    #: ``nova replay`` exit status for this refusal (also under ``--dry-run``).
    exit_code = 3
    #: Divergence kind reported instead under ``--permissive``.
    kind = "override_unenforceable"

    def __init__(
        self, unenforceable: list[dict[str, Any]], *, intervention: bool = False
    ) -> None:
        self.unenforceable = list(unenforceable)
        describe = self.describe_intervention if intervention else self.describe
        super().__init__(describe(self.unenforceable))

    @staticmethod
    def describe_intervention(unenforceable: list[dict[str, Any]]) -> str:
        """The same refusal for ``--mode intervention``, which intercepts no tool."""
        names = ", ".join(repr(u["tool_name"]) for u in unenforceable)
        return (
            f"replay.yaml tool_overrides `allow: false` cannot be enforced for {names}: "
            "--mode intervention intercepts no tool, so a call to it would run live. A "
            f"strict replay refuses to start{INTERVENTION_PERMISSIVE_ADVICE}"
        )

    @staticmethod
    def describe(unenforceable: list[dict[str, Any]]) -> str:
        detail = "; ".join(
            f"{u['tool_name']!r} (transport {visible(', '.join(u['transports']))})"
            for u in unenforceable
        )
        return (
            "replay.yaml tool_overrides `allow: false` cannot be enforced for "
            f"{detail}: replay does not intercept that transport, so the tool would "
            "run live. A strict replay refuses to start; pass --permissive to run "
            "it anyway and report this"
        )

    def as_error(self) -> dict[str, str]:
        return {"type": self.error_type, "message": str(self)}
