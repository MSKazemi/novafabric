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

"""Compare what MLflow holds about a run with what a capsule holds (experimental).

:func:`compare_run` reads one MLflow run, and the traces MLflow tied to it, and sets them
beside one capsule. It only reads, on both sides. Every item gets one state, and these are
kept apart:

- ``same`` / ``different`` — both sides hold a value;
- ``missing`` — a side was read and holds nothing. That is not proof that nothing happened;
- ``not_readable`` — a side could not be read in full, so nothing is said about it;
- ``not_comparable`` — both were read, but the two values do not mean the same thing;
- ``inconclusive`` — the capsule shows that calls may be missing from its count, so the two
  counts give no verdict.

Each side is also described in ``sources``: its capture mode, the count it *states* (never
one taken from what was observed) and the fixed codes of what limits it. A call count names
in ``lower_bound`` the sides whose count may be short. MLflow is always one of them.

There is no score and no "complete" state: neither side shows what neither observed. That
the run and the capsule describe one execution is the caller's statement, except where the
``capsule_run_id`` and ``capsule_digest`` tags say so, and tags can be edited.

Counting spans means that MLflow sends the spans, with any prompts in them, to this
process. Only counts are kept. As in :mod:`novafabric.interop.mlflow_link`,
``MLFLOW_TRACKING_URI`` is not consulted and ``mlflow`` is an optional import. No redirect
is followed. A run can have traces in any experiment, so all that the caller may see are
searched.
"""

from __future__ import annotations

import json
import os
import re
import socket
from collections.abc import Callable, Mapping
from functools import partial
from pathlib import Path
from typing import Annotated, Any, Literal, NamedTuple, Protocol
from urllib.parse import urlsplit
from urllib.request import getproxies, proxy_bypass

from pydantic import BaseModel, ConfigDict, Field

from novafabric._capsule_fs import CapsuleRequiredFileError
from novafabric.capture.record_roles import count_logical_model_calls_in_file
from novafabric.capture.secrets import redact_secrets_in_text
from novafabric.evidence.completeness import (
    _NO_ACTIVE_HOOKS,
    CoverageReport,
    _emitters_and_uncertain,
    _recorded_int,
    compute_coverage,
    recorded_capture_level,
    recorded_wire_capture,
)
from novafabric.interop.mlflow_link import (
    _ID_RE,
    TAG_CAPSULE_DIGEST,
    TAG_CAPSULE_RUN_ID,
    MlflowLinkError,
    _capsule_identity,
    _default_client,
    _describe_source,
    _quiet_mlflow,
    _refuse_databricks,
)
from novafabric.interop.mlflow_registry import _failure
from novafabric.interop.mlflow_sync import _VIEW_ALL, TAG_SYNC_RECORD_ID

#: 0.2.0 added the item state ``inconclusive``; 0.3.0 ``sources``, ``lower_bound`` and
#: ``independent_outcome``.
SCHEMA_VERSION: Literal["0.3.0"] = "0.3.0"
_TAG_GIT_COMMIT = "mlflow.source.git.commit"
_SPAN_STATS = "mlflow.trace.sizeStats"
_PAGE = 100
_MAX_TRACES = 1000
_MAX_EXPERIMENTS = 10_000
_MAX_CHARS = 128
#: Seconds to accept the first connection, unless MLflow's own timeout is set.
_CONNECT_TIMEOUT_S = 10.0
_SHA_RE = re.compile(r"[0-9a-f]{7,64}")

#: A capture mode whose records were written from someone else's account of the run.
_IMPORT_MODES = frozenset({"otel-import", "manual"})
#: What no read used here shows about MLflow's side.
_MLFLOW_LIMITS: tuple[Limit, ...] = (
    "sampling_not_visible",
    "export_drops_not_visible",
    "deleted_traces_not_visible",
    "hidden_experiments_not_searched",
)
_CALL_STREAMS = {"model_calls": "model-calls.jsonl", "tool_calls": "tool-calls.jsonl"}
_MODEL_SPANS = frozenset({"LLM", "CHAT_MODEL", "EMBEDDING"})
#: MLflow says FAILED or KILLED, a capsule failure or aborted; which one depends on who
#: noticed the end, so only success against no success is compared.
_CAPSULE_OUTCOMES = {
    "success": True, "COMPLETE": True, "failure": False, "FAILED": False, "aborted": False,
}
_MLFLOW_OUTCOMES = {"FINISHED": True, "FAILED": False, "KILLED": False}

Side = Literal["capsule", "mlflow"]
ItemState = Literal[
    "same", "different", "missing", "not_readable", "not_comparable", "inconclusive"
]
#: Why a source may hold less than happened. Fixed words, never server or free text.
Limit = Literal[
    "no_capture_hook",
    "capture_truncated",
    "drops_uncertain",
    "import_spans_skipped",
    "pod_sync_incomplete",
    "import_scope",
    "records_lost",
    "unusable_file",
    "sampling_not_visible",
    "export_drops_not_visible",
    "deleted_traces_not_visible",
    "hidden_experiments_not_searched",
    "untyped_spans",
]


class CompareClient(Protocol):
    """The three ``mlflow.tracking.MlflowClient`` methods used here."""

    def get_run(self, run_id: str) -> Any: ...

    def search_experiments(self, **options: Any) -> Any: ...

    def search_traces(self, **options: Any) -> Any: ...


class ComparedItem(BaseModel):
    """One thing both sides can hold."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    item: str
    state: ItemState
    #: The sides that hold nothing (``missing``), were not read (``not_readable``) or may
    #: be short (``inconclusive``).
    sides: tuple[Side, ...] = ()
    reason: str | None = None
    capsule: str | int | None = None
    mlflow: str | int | None = None
    #: For a call count, the sides whose count may be short of what happened.
    lower_bound: tuple[Side, ...] = ()


class CapsuleDenominator(BaseModel):
    """What the capsule states there was to record. ``None``: it states nothing."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    model_calls: int | None = None
    tool_calls: int | None = None
    #: Spans an OTLP importer says it received.
    spans: int | None = None
    basis: Literal["manifest_count", "import_spans_seen"] | None = None


class MlflowDenominator(BaseModel):
    """What MLflow states it stored for the traces read. ``None``: it states nothing."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    spans: int | None = None
    #: Not knowable: a trace that was never stored leaves nothing to count.
    executions: None = None
    basis: Literal["mlflow_trace_size_stats"] | None = None


class _Source(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    capture_mode: str
    capture_level: str
    limits: tuple[Limit, ...] = ()


class CapsuleSource(_Source):
    source: Literal["capsule"] = "capsule"
    denominator: CapsuleDenominator


class MlflowSource(_Source):
    source: Literal["mlflow"] = "mlflow"
    denominator: MlflowDenominator


class RunComparison(BaseModel):
    """What MLflow holds about one run, beside one capsule. Unsigned."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["0.1.0", "0.2.0", "0.3.0"] = SCHEMA_VERSION
    mlflow_run_id: str
    mlflow_source: str | None = None
    #: ``found``, ``deleted`` (still readable), ``not_found`` or why it was not read.
    mlflow_run: str
    #: ``None``: not read.
    mlflow_traces: int | None = None
    #: Spans with no type. A model or tool call may be among them; they are not counted.
    mlflow_untyped_spans: int | None = None
    items: tuple[ComparedItem, ...]
    #: Empty in a report older than 0.3.0.
    sources: tuple[Annotated[CapsuleSource | MlflowSource, Field(discriminator="source")], ...] = ()
    #: No independent party observes what a call did; a record is not upgraded to one.
    independent_outcome: Literal["unsupported"] | None = None


class _Unreadable(Exception):
    """Why a side cannot be used; the text is a fixed word, never an error message."""


def _value(raw: object) -> str | int | None:
    """A value to show: a count, or bounded text without secrets. None: nothing held."""
    if isinstance(raw, int):
        return raw or None
    if not isinstance(raw, str) or not raw.strip():
        return None
    return redact_secrets_in_text(raw.strip())[:_MAX_CHARS]


def _item(name: str, capsule: object, mlflow: object, same: bool | None = None) -> ComparedItem:
    """Compare two raw values. An ``_Unreadable`` value is a side that was not read."""
    sides: dict[Side, object] = {"capsule": capsule, "mlflow": mlflow}
    shown = {s: None if isinstance(v, _Unreadable) else _value(v) for s, v in sides.items()}
    unread = tuple(s for s, v in sides.items() if isinstance(v, _Unreadable))
    missing = tuple(s for s in sides if shown[s] is None)
    state: ItemState
    reason = None
    if unread:
        state, missing = "not_readable", unread
        reason = ", ".join(dict.fromkeys(str(sides[s]) for s in unread))
    elif missing:
        state = "missing"
    else:
        state = "same" if (capsule == mlflow if same is None else same) else "different"
    return ComparedItem(
        item=name, state=state, sides=missing, reason=reason,
        capsule=shown["capsule"], mlflow=shown["mlflow"],
    )


def _outcome(capsule: object, mlflow: object, tags: Mapping[str, str]) -> ComparedItem:
    ours = _CAPSULE_OUTCOMES.get(capsule) if isinstance(capsule, str) else None
    theirs = _MLFLOW_OUTCOMES.get(mlflow) if isinstance(mlflow, str) else None
    compared = _item("outcome", capsule, mlflow, same=ours == theirs)
    if compared.state not in ("same", "different"):
        return compared
    if TAG_SYNC_RECORD_ID in tags:
        reason = "the MLflow status is that of the published record, not of the job"
    elif theirs is None:
        reason = "the MLflow run has not ended"
    elif ours is None:
        reason = "the capsule status has no MLflow equivalent"
    else:
        return compared
    return compared.model_copy(update={"state": "not_comparable", "reason": reason})


def _git(capsule: object, mlflow: object) -> ComparedItem:
    same = None
    if isinstance(capsule, str) and isinstance(mlflow, str):
        a, b = capsule.strip().lower(), mlflow.strip().lower()
        if _SHA_RE.fullmatch(a) and _SHA_RE.fullmatch(b):  # either may be abbreviated
            same = a.startswith(b) or b.startswith(a)
    return _item("git_commit", capsule, mlflow, same=same)


def _possible_loss(
    report: CoverageReport, metadata: object, uncertain: Mapping[str, int], stream: str
) -> list[Limit]:
    """Why calls may be missing from *stream*; empty: no sign of it."""
    state = metadata.get("wire_capture") if isinstance(metadata, dict) else None
    reasons: list[Limit] = []
    if isinstance(state, str) and state in _NO_ACTIVE_HOOKS:
        reasons.append("no_capture_hook")
    elif state == "scoped-truncated":
        reasons.append("capture_truncated")
    sync = metadata.get("in_pod_capsule_sync") if isinstance(metadata, dict) else None
    if sync in ("failed", "damaged"):
        reasons.append("pod_sync_incomplete")
    if stream in uncertain:
        reasons.append("drops_uncertain")
    # The count does not say whether a skipped span was a model or tool call.
    if report.import_spans and report.import_spans.skipped:
        reasons.append("import_spans_skipped")
    return reasons


class _CapsuleCalls(NamedTuple):
    """One call count of the capsule and what may make it short."""

    total: object
    #: Signs that calls may be missing: no verdict is given.
    loss: list[Limit]
    #: Other limits on the count: it is a lower bound and keeps its verdict.
    bounds: list[Limit]


def _calls(name: str, ours: _CapsuleCalls, mlflow: object, imported: bool) -> ComparedItem:
    """A call count. A capsule count that may be short gets no verdict."""
    compared = _item(name, ours.total, mlflow)
    short = imported or ours.loss or ours.bounds
    update: dict[str, object] = {"lower_bound": ("capsule", "mlflow") if short else ("mlflow",)}
    if ours.loss and compared.state != "not_readable":
        update.update(state="inconclusive", sides=("capsule",), reason=", ".join(ours.loss))
    return compared.model_copy(update=update)


def _capsule_calls(directory: Path, run_id: str, metadata: object) -> dict[str, _CapsuleCalls]:
    """The model call and tool call counts of the capsule, by stream.

    A known loss makes a count unreadable; a possible one is named beside it.
    """
    try:
        report = compute_coverage(directory, run_id)
        uncertain = _emitters_and_uncertain(directory)[1]
        streams = {stream.stream: stream for stream in report.streams}
        counts: dict[str, object] = {
            "model-calls.jsonl": count_logical_model_calls_in_file(
                directory / "model-calls.jsonl", required=True
            ),
            "tool-calls.jsonl": streams["tool-calls.jsonl"].observed,
        }
    except CapsuleRequiredFileError:
        unusable = _CapsuleCalls(_Unreadable("unusable_file"), [], ["unusable_file"])
        return dict.fromkeys(_CALL_STREAMS.values(), unusable)
    calls = {}
    for name, count in counts.items():
        bounds: list[Limit] = []
        if streams[name].state == "missing" or report.capture_incomplete:
            # The count is a lower bound, so neither "same" nor "different" would be sound.
            count, bounds = _Unreadable("records_lost"), ["records_lost"]
        loss = _possible_loss(report, metadata, uncertain, name)
        calls[name] = _CapsuleCalls(count, loss, bounds)
    return calls


def _stated(raw: object) -> str:
    """A capture mode or level as the manifest wrote it: bounded, without secrets."""
    return str(_value(str(raw)) or "unknown") if raw else "unknown"


def _capsule_source(
    manifest: Mapping[str, Any], calls: Mapping[str, _CapsuleCalls]
) -> CapsuleSource:
    """The capsule's side: its denominator comes from what the manifest states, only."""
    mode = str(manifest.get("capture_mode") or "")
    metadata = manifest.get("metadata")
    metadata = metadata if isinstance(metadata, dict) else {}
    denominator = CapsuleDenominator()
    if mode == "otel-import":
        # The counts of an imported manifest are what the importer kept, not what there was.
        seen = _recorded_int(metadata.get("otlp.spans_seen"))
        if seen is not None:
            denominator = CapsuleDenominator(spans=seen, basis="import_spans_seen")
    else:
        models = _recorded_int(manifest.get("model_call_count"))
        tools = _recorded_int(manifest.get("tool_call_count"))
        if models is not None or tools is not None:
            denominator = CapsuleDenominator(
                model_calls=models, tool_calls=tools, basis="manifest_count"
            )
    limits: list[Limit] = ["import_scope"] if mode in _IMPORT_MODES else []
    for count in calls.values():
        limits += [*count.loss, *count.bounds]
    return CapsuleSource(
        capture_mode=_stated(mode),
        capture_level=_stated(recorded_capture_level(dict(manifest))),
        denominator=denominator,
        limits=tuple(dict.fromkeys(limits)),
    )


def _mlflow_source(spans: int | None, untyped: int | None) -> MlflowSource:
    return MlflowSource(
        capture_mode="mlflow-stored-traces",
        capture_level="unknown",
        denominator=MlflowDenominator(
            spans=spans, basis=None if spans is None else "mlflow_trace_size_stats"
        ),
        limits=(*_MLFLOW_LIMITS, "untyped_spans") if untyped else _MLFLOW_LIMITS,
    )


def _every(search: Callable[..., Any], limit: int, page_size: int, reason: str) -> list[Any]:
    """All results of a paged search, or ``_Unreadable(reason)`` beyond *limit*."""
    found: list[Any] = []
    token = None
    for _ in range(limit // page_size):
        page = search(max_results=page_size, page_token=token)
        found.extend(page)
        token = getattr(page, "token", None)
        if not token:
            return found
    raise _Unreadable(reason)


def _expected_spans(info: Any) -> int:
    """The span count MLflow recorded for the trace; without one, nothing can be counted."""
    try:
        count = json.loads(info.trace_metadata[_SPAN_STATS])["num_spans"]
    except (AttributeError, KeyError, TypeError, ValueError):
        count = None
    if type(count) is not int or count < 1:
        raise _Unreadable("trace_span_count_unknown")
    return count


def _mlflow_calls(
    client: CompareClient, experiment: str, run_id: str
) -> tuple[object, object, int | None, int | None, int | None]:
    """``(model calls, tool calls, traces, untyped spans, recorded spans)`` in MLflow.

    The last is MLflow's own count of the spans it stored, ``None`` when no trace states one.
    """
    try:
        everywhere = _every(
            partial(client.search_experiments, view_type=_VIEW_ALL),
            _MAX_EXPERIMENTS, 1000, "too_many_experiments",
        )
        places = sorted({experiment, *(str(e.experiment_id) for e in everywhere)})
        traces = partial(client.search_traces, locations=places, run_id=run_id)

        def search(spans: bool) -> dict[str, Any]:
            """Traces by id: one can come twice when a page boundary moves."""
            found = _every(
                partial(traces, include_spans=spans), _MAX_TRACES, _PAGE, "too_many_traces"
            )
            return {str(trace.info.trace_id): trace for trace in found}

        # MLflow leaves a trace whose spans it cannot load out of a search with spans, with
        # only a log line, so the traces are listed without spans first.
        listed = {trace_id: trace.info for trace_id, trace in search(False).items()}
        if any(str(info.state) == "IN_PROGRESS" for info in listed.values()):
            raise _Unreadable("trace_in_progress")
        loaded = search(True) if listed else {}
        if loaded.keys() != listed.keys():
            raise _Unreadable("trace_spans_unavailable")
        models = tools = untyped = recorded = 0
        for trace_id, trace in loaded.items():
            types = {span.span_id: span.span_type for span in trace.data.spans}
            expected = _expected_spans(listed[trace_id])
            if len(types) < expected:
                raise _Unreadable("trace_spans_unavailable")
            recorded += expected
            for span in trace.data.spans:
                if span.span_type in _MODEL_SPANS:
                    # A framework's model span around the client's own is one call.
                    models += types.get(span.parent_id) not in _MODEL_SPANS
                elif span.span_type == "TOOL":
                    tools += 1
                elif span.span_type in (None, "UNKNOWN"):
                    untyped += 1
    except _Unreadable as exc:
        return exc, exc, None, None, None
    except Exception as exc:  # noqa: BLE001 — third-party client; classified
        failed = _Unreadable(_failure("mlflow_search_traces_failed", exc))
        return failed, failed, None, None, None
    return models, tools, len(listed), untyped, recorded or None


def _require_reachable(tracking_uri: str) -> None:
    """Raise ``_Unreadable`` when the server of *tracking_uri* accepts no connection.

    MLflow tries a connection that cannot be made 8 times, for up to 120 seconds each,
    with about 4 minutes of waits between them. Its settings are left alone, because it
    retries the errors of a working server with the same ones. A server behind a proxy,
    or an address that is not HTTP, is left to MLflow.
    """
    try:
        parts = urlsplit(tracking_uri)
        if parts.scheme not in ("http", "https"):
            return
        host = parts.hostname
        port = parts.port or (443 if parts.scheme == "https" else 80)
        if not host:
            raise _Unreadable("unavailable")
        proxies = getproxies()
        if (parts.scheme in proxies or "all" in proxies) and not proxy_bypass(host):
            return
        try:
            timeout = float(int(os.environ["MLFLOW_HTTP_REQUEST_TIMEOUT"]))
        except (KeyError, ValueError):
            timeout = 0.0
        chosen = timeout if timeout > 0 else _CONNECT_TIMEOUT_S
        with socket.create_connection((host, port), timeout=chosen):
            pass
    except TimeoutError:
        raise _Unreadable("timeout") from None
    except OSError:
        raise _Unreadable("unreachable") from None
    except ValueError:  # a malformed URL, or a host name that cannot be encoded
        raise _Unreadable("unavailable") from None


def compare_run(
    capsule_dir: str | Path,
    mlflow_run_id: str,
    *,
    tracking_uri: str | None = None,
    client: CompareClient | None = None,
) -> RunComparison:
    """Compare the capsule with the MLflow run; see the module docstring.

    A remote failure is reported in the items, not raised.

    Raises:
        MlflowLinkError: bad run id, unusable capsule or invalid seal, no destination, or
            ``mlflow`` not installed or rejecting ``tracking_uri``, a client of another
            address, or a Databricks tracking URI.
    """
    if not _ID_RE.fullmatch(mlflow_run_id):
        raise MlflowLinkError(f"not an MLflow run id: {mlflow_run_id[:64]!r}")
    directory = Path(capsule_dir)
    capsule_run_id, digest, _, manifest = _capsule_identity(directory)
    _refuse_databricks(client, tracking_uri)  # before a client of it exists
    dial = tracking_uri if client is None else None
    if client is None:
        if tracking_uri is None:
            raise MlflowLinkError("a client or a tracking_uri is needed")
        client = _default_client(tracking_uri)  # type: ignore[assignment]
    elif tracking_uri is not None and getattr(client, "tracking_uri", None) != tracking_uri:
        raise MlflowLinkError("the client does not say that it reads this tracking_uri")
    assert client is not None  # noqa: S101 — narrowed above

    tags: Mapping[str, str] = {}
    traces = untyped = spans = None
    tag_run: object
    tag_digest: object
    status: object
    commit: object
    models: object
    tools: object
    try:
        if dial is not None:
            _require_reachable(dial)
        with _quiet_mlflow(redirects=False):
            run = client.get_run(mlflow_run_id)
        if str(run.info.run_id) != mlflow_run_id:
            raise _Unreadable("identity_mismatch")
        tags, status = dict(run.data.tags), str(run.info.status)
        experiment = str(run.info.experiment_id)
        run_state = "deleted" if str(run.info.lifecycle_stage) == "deleted" else "found"
    except Exception as exc:  # noqa: BLE001 — third-party client; classified
        run_state = str(exc) if isinstance(exc, _Unreadable) else _failure("mlflow_get_run", exc)
        # The server's own "no such run" is an answer: MLflow holds nothing for it.
        nothing = None if run_state == "not_found" else _Unreadable(run_state)
        tag_run = tag_digest = status = commit = models = tools = nothing
    else:
        tag_run, tag_digest = tags.get(TAG_CAPSULE_RUN_ID), tags.get(TAG_CAPSULE_DIGEST)
        commit = tags.get(_TAG_GIT_COMMIT)
        with _quiet_mlflow(redirects=False):
            models, tools, traces, untyped, spans = _mlflow_calls(
                client, experiment, mlflow_run_id
            )

    git = manifest.get("git")
    _, hook_state = recorded_wire_capture(dict(manifest))
    # The hook state can be under ``tags`` (an adapter's capsule); the copy back from a
    # pod is recorded under ``metadata`` only.
    metadata = manifest.get("metadata")
    signals = dict(metadata) if isinstance(metadata, dict) else {}
    signals["wire_capture"] = hook_state
    ours = _capsule_calls(directory, capsule_run_id, signals)
    imported = str(manifest.get("capture_mode")) in _IMPORT_MODES
    return RunComparison(
        mlflow_run_id=mlflow_run_id,
        mlflow_source=_describe_source(tracking_uri),
        mlflow_run=run_state,
        mlflow_traces=traces,
        mlflow_untyped_spans=untyped,
        items=(
            _item("capsule_run_id", capsule_run_id, tag_run),
            _item("capsule_digest", digest, tag_digest),
            _outcome(manifest.get("status"), status, tags),
            _git(git.get("commit_sha") if isinstance(git, dict) else None, commit),
            *(
                _calls(name, ours[stream], theirs, imported)
                for (name, stream), theirs in zip(
                    _CALL_STREAMS.items(), (models, tools), strict=True
                )
            ),
        ),
        sources=(_capsule_source(manifest, ours), _mlflow_source(spans, untyped)),
        independent_outcome="unsupported",
    )
