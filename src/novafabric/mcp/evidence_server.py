"""Read-only MCP evidence server over stdio (issue #244). **Experimental.**

Run it as::

    nova mcp serve --scope ./runs [--scope DIR ...]
    python -m novafabric.mcp.evidence_server --scope ./runs [--scope DIR ...]

(``nova mcp serve`` is a thin launcher that hands its arguments to :func:`main`.)

An MCP client (an IDE assistant, an agent host) starts this process and talks
newline-delimited JSON-RPC 2.0 over its stdin/stdout, the MCP stdio transport.
It offers seven tools, all implemented in :mod:`novafabric.mcp.evidence_tools`:

* ``list_capsules`` — the capsules directly under the scope directories, paged;
* ``get_capsule_summary`` — allowlisted manifest fields of one capsule;
* ``diff_capsules`` — what two manifests claim, compared: summary fields and
  evidence file digests, with no digest value or content returned;
* ``get_capsule_lineage`` — one capsule's own lineage edges (structural fields
  only, paged) and its run links; the registry lineage store is not read;
* ``verify_capsule`` — offline seal verification of one capsule, from the
  capsule alone;
* ``verify_bundle`` — offline verification of one Evidence Bundle ``.zip`` in a
  scope directory;
* ``replay_support`` — which ``nova replay`` modes have no known blocker for one
  capsule, and why the others do; executes nothing.

This is **not** ``nova mcp-proxy`` (a recording proxy between a client and
another MCP server) and it is not advertised by the SEP-1649 Server Card that
``nova serve`` publishes (that card describes the HTTP surface). It is a
separate, local, read-only process: no network listener, no subprocess, no
writes, no prompt or response content. Logs go to stderr only; stdout carries
protocol messages and nothing else.

Protocol scope: two kinds of MCP revision, served by one process.

* **2026-07-28** has no handshake. A request names its revision and the client's
  capabilities in ``params._meta`` and is accepted or rejected on its own:
  ``server/discover``, ``tools/list`` and ``tools/call``. A ``_meta`` without
  both fields is invalid params; a revision not served is error -32022, which
  lists the ones that are. ``ping`` no longer exists, and
  ``subscriptions/listen`` is not offered because nothing here ever changes.
* **2025-11-25, 2025-06-18 and 2025-03-26** open with ``initialize``, then
  ``ping``, ``tools/list`` and ``tools/call``; any other revision requested
  there is answered with 2025-11-25, which is how that negotiation works (the
  client decides whether to continue).

A request is of the first kind when its ``_meta`` carries either of the two
fields, which older clients never send; ``initialize`` is always the second.
JSON-RPC batches are refused, as MCP 2025-06-18 removed them. Messages larger than
:data:`MAX_MESSAGE_BYTES` and tool results larger than
:data:`MAX_RESPONSE_BYTES` are refused, never truncated silently. An unexpected
failure is logged by exception type and code location only, never by its
message, which could quote capsule content (:func:`_log_failure`).

Requests are handled one at a time, in the order received. A reader thread reads
ahead (at most :data:`REQUEST_QUEUE_SIZE` requests) so that
``notifications/cancelled`` is seen while its request is still pending: a queued
request is then dropped without running, and a running one is never answered.
Nothing else is ever sent for a cancelled request, and ``initialize`` cannot be
cancelled. A running tool is not interrupted (Python cannot stop a thread): it
runs to its end or its time limit, and the requests behind it wait as they would
have.

Every ``tools/call`` runs under a wall-clock limit (``--call-timeout``,
:data:`DEFAULT_CALL_TIMEOUT_SECONDS` by default). The tool runs on a daemon
worker thread while the session waits for it; a call still running at the limit
is answered with a ``timeout`` tool error and its eventual result is discarded,
so a slow disk or a huge capsule can never produce a late or partial answer.
Python cannot stop a thread, so the late call keeps running until its read
returns; until then every new tool call is refused with ``busy`` (at most one
late worker, never two tool calls at once), while ``ping`` and ``tools/list``
keep working; if the read never returns, only a restart clears ``busy``. Python
does not wait for the daemon worker at exit, but a read stuck in the kernel (a
hung network mount) can still delay the process's exit until it returns.

The protocol, privacy, adversarial and offline contract is pinned by
``tests/mcp_evidence_server/test_conformance_gate.py`` (issue #245).
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import os
import queue
import sys
import threading
import traceback
from dataclasses import dataclass, field
from typing import Any, BinaryIO, Final

from novafabric.mcp.evidence_tools import (
    BUNDLE_VERIFICATION_LEVEL,
    REPLAY_SUPPORT_BASIS,
    VERIFICATION_LEVEL,
    EvidenceScope,
    EvidenceToolError,
    ScopeError,
)

__all__ = [
    "CALL_TIMEOUT",
    "DEFAULT_CALL_TIMEOUT_SECONDS",
    "HANDSHAKE_PROTOCOL_VERSIONS",
    "MAX_CALL_TIMEOUT_SECONDS",
    "MAX_MESSAGE_BYTES",
    "MAX_RESPONSE_BYTES",
    "MODERN_PROTOCOL_VERSIONS",
    "REQUEST_QUEUE_SIZE",
    "SERVER_BUSY",
    "SERVER_NAME",
    "SUPPORTED_PROTOCOL_VERSIONS",
    "TOOLS",
    "UNSUPPORTED_PROTOCOL_VERSION",
    "WORKER_THREAD_NAME",
    "EvidenceServer",
    "main",
    "serve",
]

_log = logging.getLogger(__name__)

SERVER_NAME: Final[str] = "novafabric-evidence"

#: Revisions with no handshake: each request states its revision in ``_meta``.
MODERN_PROTOCOL_VERSIONS: Final[tuple[str, ...]] = ("2026-07-28",)
#: Revisions opened by ``initialize``, newest first. The first is offered when the
#: client asks for one not listed.
HANDSHAKE_PROTOCOL_VERSIONS: Final[tuple[str, ...]] = ("2025-11-25", "2025-06-18", "2025-03-26")
#: Every revision the server speaks, newest first.
SUPPORTED_PROTOCOL_VERSIONS: Final[tuple[str, ...]] = (
    MODERN_PROTOCOL_VERSIONS + HANDSHAKE_PROTOCOL_VERSIONS
)

#: ``structuredContent`` exists from this revision on.
_STRUCTURED_FROM: Final[str] = "2025-06-18"

#: The ``_meta`` keys of the handshake-free revisions.
_META_VERSION: Final[str] = "io.modelcontextprotocol/protocolVersion"
_META_CLIENT_CAPABILITIES: Final[str] = "io.modelcontextprotocol/clientCapabilities"
_META_SERVER_INFO: Final[str] = "io.modelcontextprotocol/serverInfo"
_ENVELOPE: Final[tuple[str, str]] = (_META_VERSION, _META_CLIENT_CAPABILITIES)

#: Longest requested revision echoed back in an unsupported-version error.
_MAX_ECHOED_VERSION: Final[int] = 64

#: Largest accepted inbound message (one line), in bytes.
MAX_MESSAGE_BYTES: Final[int] = 1024 * 1024
#: Requests read ahead of the one being handled. Past this the server stops
#: reading, and a cancellation further down the pipe is seen only when there is room.
REQUEST_QUEUE_SIZE: Final[int] = 32
#: Largest tool result returned, in bytes of its JSON text.
MAX_RESPONSE_BYTES: Final[int] = 512 * 1024

PARSE_ERROR: Final[int] = -32700
INVALID_REQUEST: Final[int] = -32600
METHOD_NOT_FOUND: Final[int] = -32601
INVALID_PARAMS: Final[int] = -32602
INTERNAL_ERROR: Final[int] = -32603
#: Server-defined: a request other than ``initialize``/``ping`` before ``initialize``.
SERVER_NOT_INITIALIZED: Final[int] = -32002
#: MCP-defined: a request's ``_meta`` names a revision the server does not speak.
UNSUPPORTED_PROTOCOL_VERSION: Final[int] = -32022

RESPONSE_TOO_LARGE: Final[str] = "response_too_large"
TOOL_INTERNAL_ERROR: Final[str] = "internal_error"
#: Tool error: the call did not finish within the per-call limit.
CALL_TIMEOUT: Final[str] = "timeout"
#: Tool error: an earlier call that hit the limit is still running.
SERVER_BUSY: Final[str] = "busy"

#: Per-call wall-clock limit when the operator gives none, in seconds. Offline
#: verification reads and hashes every evidence file, so the default leaves room
#: for capsules of several gigabytes on a slow disk.
DEFAULT_CALL_TIMEOUT_SECONDS: Final[float] = 60.0
#: Largest per-call limit accepted, in seconds.
MAX_CALL_TIMEOUT_SECONDS: Final[float] = 3600.0
#: Name of the worker thread a tool call runs on.
WORKER_THREAD_NAME: Final[str] = "mcp-evidence-tool"
_READER_THREAD_NAME: Final[str] = "mcp-evidence-reader"
_CANCELLED_METHOD: Final[str] = "notifications/cancelled"

_READ_ONLY: Final[dict[str, bool]] = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}

_CAPSULE_ARGS: Final[dict[str, Any]] = {
    "capsule": {
        "type": "string",
        "description": "Capsule directory name, as list_capsules returns it (one path segment).",
        "minLength": 1,
        "maxLength": 255,
    },
    "root": {
        "type": "integer",
        "minimum": 0,
        "description": "Scope index; needed only when two scopes hold the same capsule name.",
    },
}

#: The ``tools/list`` result. Every tool is read-only and closed-world.
TOOLS: Final[list[dict[str, Any]]] = [
    {
        "name": "list_capsules",
        "title": "List capsules in scope",
        "description": (
            "List the Run Capsule directories directly under the server's scope "
            "directories, one page at a time. Returns scope index, capsule name and "
            "whether a seal is present (not whether it verifies). skipped_unreadable "
            "counts directories that could not be examined."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "root": _CAPSULE_ARGS["root"],
                "cursor": {"type": "string", "description": "next_cursor from a previous page."},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200},
            },
            "additionalProperties": False,
        },
        "annotations": _READ_ONLY,
    },
    {
        "name": "get_capsule_summary",
        "title": "Summarize one capsule",
        "description": (
            "Return allowlisted manifest fields of one capsule (run id, status, times, "
            "call counts, usage totals) and the names of evidence files. Never returns "
            "prompts, responses, tool arguments, the command line or the host field; a "
            "field value not of its expected form (such as a path, an e-mail address or "
            "a sentence) is left out and its field named. File names are as recorded. "
            "capture_incomplete or capture_tampered true "
            "means the record is not to be trusted as complete, as does torn_streams (a "
            "record was cut short); tampered true means its seal was removed. When "
            "capture_gaps names wire_capture, a call count of 0 does not mean no call was "
            "made. Does not verify a seal: use verify_capsule."
        ),
        "inputSchema": {
            "type": "object",
            "properties": _CAPSULE_ARGS,
            "required": ["capsule"],
            "additionalProperties": False,
        },
        "annotations": _READ_ONLY,
    },
    {
        "name": "diff_capsules",
        "title": "Compare two capsules' manifests",
        "description": (
            "Compare what two capsules' manifests claim: the summary fields (same, "
            "different, or on one side only) and the evidence files (only on one side, "
            "or with a different digest). Opens no evidence file and returns no digest "
            "value, prompt or response; a field value not of its expected form is "
            "withheld, and file names are as recorded. A side with tampered true had its seal "
            "removed. Does not check either seal: use verify_capsule on each side."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "capsule_a": _CAPSULE_ARGS["capsule"],
                "capsule_b": _CAPSULE_ARGS["capsule"],
                "root_a": _CAPSULE_ARGS["root"],
                "root_b": _CAPSULE_ARGS["root"],
            },
            "required": ["capsule_a", "capsule_b"],
            "additionalProperties": False,
        },
        "annotations": _READ_ONLY,
    },
    {
        "name": "get_capsule_lineage",
        "title": "Show one capsule's own lineage",
        "description": (
            "Return the lineage edges recorded inside one capsule (lineage.jsonl), one "
            "page at a time, as structural fields only (ids, edge type, direction, "
            "endpoint kind, run id, asset reference), plus the manifest's parent, replay "
            "and session links. Free-form blocks, registry locations, and any value not of "
            "its field's expected form (such as a path, URL or sentence) are left out and "
            "named. The registry lineage store is not read. seal_check says how the file "
            "compares with the signed manifest; no edges are returned for one changed or "
            "added after sealing, or for a capsule whose seal was removed (tampered "
            "true). Does not verify the seal: use verify_capsule."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "capsule": _CAPSULE_ARGS["capsule"],
                "root": _CAPSULE_ARGS["root"],
                "cursor": {"type": "string", "description": "next_cursor from a previous page."},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200},
            },
            "required": ["capsule"],
            "additionalProperties": False,
        },
        "annotations": _READ_ONLY,
    },
    {
        "name": "verify_capsule",
        "title": "Verify one capsule offline",
        "description": (
            "Verify one capsule's NovaSeal seal. Scope of the check: "
            + VERIFICATION_LEVEL
            + ". valid is true only when every check passed. sealed_manifest_digest names "
            "the sealed manifest that was checked; quote it together with valid. Its status "
            "removal_not_checked means there is no seal and the NovaSeal log was not searched, so "
            "a removed seal is not ruled out."
        ),
        "inputSchema": {
            "type": "object",
            "properties": _CAPSULE_ARGS,
            "required": ["capsule"],
            "additionalProperties": False,
        },
        "annotations": _READ_ONLY,
    },
    {
        "name": "verify_bundle",
        "title": "Verify one Evidence Bundle offline",
        "description": (
            "Verify one Evidence Bundle .zip that sits directly in a scope directory. "
            "Scope of the check: " + BUNDLE_VERIFICATION_LEVEL + ". valid is true only "
            "when every check passed; with signer_trust unanchored it shows the bundle "
            "is consistent, not who made it."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "bundle": {
                    "type": "string",
                    "description": "File name of the .zip, one path segment.",
                },
                "root": _CAPSULE_ARGS["root"],
            },
            "required": ["bundle"],
            "additionalProperties": False,
        },
        "annotations": _READ_ONLY,
    },
    {
        "name": "replay_support",
        "title": "Report one capsule's replay support",
        "description": (
            "Report, per nova replay mode, whether it is blocked, unknown or has "
            "no_known_blocker for one capsule, with reason codes. Scope: "
            + REPLAY_SUPPORT_BASIS
            + "."
        ),
        "inputSchema": {
            "type": "object",
            "properties": _CAPSULE_ARGS,
            "required": ["capsule"],
            "additionalProperties": False,
        },
        "annotations": _READ_ONLY,
    },
]

_TOOL_ARGS: Final[dict[str, frozenset[str]]] = {
    "list_capsules": frozenset({"root", "cursor", "limit"}),
    "get_capsule_summary": frozenset({"capsule", "root"}),
    "diff_capsules": frozenset({"capsule_a", "capsule_b", "root_a", "root_b"}),
    "get_capsule_lineage": frozenset({"capsule", "root", "cursor", "limit"}),
    "verify_capsule": frozenset({"capsule", "root"}),
    "verify_bundle": frozenset({"bundle", "root"}),
    "replay_support": frozenset({"capsule", "root"}),
}

_INSTRUCTIONS: Final[str] = (
    "Read-only access to NovaFabric Run Capsules in the directories the operator "
    "allowed. 'root' is the index of a scope directory in the order the operator "
    "gave them. No tool returns prompt or response content. A summary is not a "
    "verification; only verify_capsule with valid=true says the seal checked out, "
    "and only verify_bundle speaks for an Evidence Bundle."
)


class _RpcError(Exception):
    def __init__(self, code: int, message: str, data: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


def _error(
    req_id: object, code: int, message: str, data: dict[str, Any] | None = None
) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": error}


def _method_not_found(method: str) -> _RpcError:
    return _RpcError(METHOD_NOT_FOUND, f"method not found: {method[:64]}")


def _check_envelope(meta: object) -> None:
    """Refuse a handshake-free request whose ``_meta`` is not acceptable."""
    fields: dict[str, Any] = meta if isinstance(meta, dict) else {}
    missing = [key for key in _ENVELOPE if key not in fields]
    if missing:
        raise _RpcError(INVALID_PARAMS, f"params._meta is missing {' and '.join(missing)}")
    version = fields[_META_VERSION]
    if not isinstance(version, str):
        raise _RpcError(INVALID_PARAMS, f"params._meta {_META_VERSION} must be a string")
    if not isinstance(fields[_META_CLIENT_CAPABILITIES], dict):
        raise _RpcError(
            INVALID_PARAMS, f"params._meta {_META_CLIENT_CAPABILITIES} must be an object"
        )
    if version not in MODERN_PROTOCOL_VERSIONS:
        raise _RpcError(
            UNSUPPORTED_PROTOCOL_VERSION,
            "unsupported protocol version",
            {
                "supported": list(MODERN_PROTOCOL_VERSIONS),
                "requested": version[:_MAX_ECHOED_VERSION],
            },
        )


def _server_info() -> dict[str, str]:
    from novafabric import __version__  # noqa: PLC0415

    return {"name": SERVER_NAME, "version": __version__}


def _capabilities() -> dict[str, Any]:
    return {"tools": {"listChanged": False}}


def _cacheable(result: dict[str, Any]) -> dict[str, Any]:
    """*result* with the caching fields 2026-07-28 requires: stale at once, not shared."""
    return {**result, "ttlMs": 0, "cacheScope": "private"}


def _valid_id(value: object) -> bool:
    return isinstance(value, str) or (isinstance(value, int) and not isinstance(value, bool))


def _check_call_timeout(value: float) -> float:
    """*value* as a usable per-call limit, or ValueError."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("call_timeout must be a number of seconds")
    try:
        seconds = float(value)
    except OverflowError as exc:  # an int too large for a float
        raise ValueError("call_timeout is out of range") from exc
    if not (math.isfinite(seconds) and 0 < seconds <= MAX_CALL_TIMEOUT_SECONDS):
        raise ValueError(
            f"call_timeout must be more than 0 and at most {MAX_CALL_TIMEOUT_SECONDS:g} seconds"
        )
    return seconds


@dataclass
class _Outcome:
    """What one tool call produced on its worker thread.

    ``finished`` and ``abandoned`` change under ``lock`` only, so a failure of a
    call that hit the limit is logged exactly once, by whichever thread sees both.
    """

    payload: dict[str, Any] | None = None
    error: BaseException | None = None
    finished: bool = False
    abandoned: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)


def _log_late_failure(name: str, exc: BaseException | None) -> None:
    """Log an unexpected failure of a call whose answer was already ``timeout``."""
    if exc is not None and not isinstance(exc, EvidenceToolError):
        _log_failure("mcp_evidence_late_tool_failed", exc, tool=name)


class EvidenceServer:
    """The MCP request handler for one stdio process. No I/O of its own.

    *call_timeout* is the wall-clock limit of one ``tools/call``, in seconds.
    """

    def __init__(
        self, scope: EvidenceScope, *, call_timeout: float = DEFAULT_CALL_TIMEOUT_SECONDS
    ) -> None:
        self._scope = scope
        self._protocol_version: str | None = None
        self._call_timeout = _check_call_timeout(call_timeout)
        #: The worker of a call that hit the limit, while it may still run.
        self._late: threading.Thread | None = None

    @property
    def call_timeout(self) -> float:
        """The per-call wall-clock limit, in seconds."""
        return self._call_timeout

    @property
    def protocol_version(self) -> str | None:
        """The revision negotiated by ``initialize``, or None without one."""
        return self._protocol_version

    def handle_line(self, raw: bytes) -> dict[str, Any] | None:
        """Handle one inbound line; the response to write, or None for none."""
        message, refusal = _parse(raw)
        return refusal if refusal is not None else self.handle_message(message)

    def handle_message(self, message: object) -> dict[str, Any] | None:
        """Handle one parsed JSON-RPC message."""
        if isinstance(message, list):
            return _error(None, INVALID_REQUEST, "JSON-RPC batches are not supported")
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return _error(None, INVALID_REQUEST, "not a JSON-RPC 2.0 message")
        method = message.get("method")
        if not isinstance(method, str):
            if "id" in message and ("result" in message or "error" in message):
                return None  # a response; this server sends no requests, so ignore it
            return _error(None, INVALID_REQUEST, "missing method")
        if "id" not in message:
            return None  # a notification (initialized, cancelled, ...): nothing to answer
        req_id = message["id"]
        if not _valid_id(req_id):
            return _error(None, INVALID_REQUEST, "id must be a string or an integer")
        params = message.get("params")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            return _error(req_id, INVALID_PARAMS, "params must be an object")
        try:
            result = self._dispatch(method, params)
        except _RpcError as exc:
            return _error(req_id, exc.code, exc.message, exc.data)
        except Exception as exc:  # never let one request end the session
            _log_failure("mcp_evidence_request_failed", exc)
            return _error(req_id, INTERNAL_ERROR, f"internal error ({type(exc).__name__})")
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    def _dispatch(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "initialize":
            return self._initialize(params)
        meta = params.get("_meta")
        if method == "server/discover" or (
            isinstance(meta, dict) and any(key in meta for key in _ENVELOPE)
        ):
            return self._dispatch_modern(method, params, meta)
        if method == "ping":
            return {}
        if self._protocol_version is None:
            raise _RpcError(SERVER_NOT_INITIALIZED, "server not initialized: send initialize first")
        if method == "tools/list":
            return {"tools": TOOLS}
        if method == "tools/call":
            result = self._call(params)
            if self._protocol_version < _STRUCTURED_FROM:
                del result["structuredContent"]
            return result
        raise _method_not_found(method)

    def _dispatch_modern(
        self, method: str, params: dict[str, Any], meta: object
    ) -> dict[str, Any]:
        """Answer one handshake-free request from the request alone."""
        _check_envelope(meta)
        if method == "server/discover":
            result = _cacheable(
                {
                    "supportedVersions": list(MODERN_PROTOCOL_VERSIONS),
                    "capabilities": _capabilities(),
                    "instructions": _INSTRUCTIONS,
                }
            )
        elif method == "tools/list":
            result = _cacheable({"tools": TOOLS})
        elif method == "tools/call":
            result = self._call(params)
        else:
            raise _method_not_found(method)
        return {"resultType": "complete", **result, "_meta": {_META_SERVER_INFO: _server_info()}}

    def _initialize(self, params: dict[str, Any]) -> dict[str, Any]:
        requested = params.get("protocolVersion")
        negotiated = HANDSHAKE_PROTOCOL_VERSIONS[0]
        if isinstance(requested, str) and requested in HANDSHAKE_PROTOCOL_VERSIONS:
            negotiated = requested
        self._protocol_version = negotiated
        return {
            "protocolVersion": negotiated,
            "capabilities": _capabilities(),
            "serverInfo": _server_info(),
            "instructions": _INSTRUCTIONS,
        }

    def _call(self, params: dict[str, Any]) -> dict[str, Any]:
        name = params.get("name")
        if not isinstance(name, str) or name not in _TOOL_ARGS:
            raise _RpcError(INVALID_PARAMS, "unknown tool")
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            raise _RpcError(INVALID_PARAMS, "arguments must be an object")
        unknown = sorted(str(key)[:64] for key in arguments if key not in _TOOL_ARGS[name])
        if unknown:
            return self._tool_error(
                "invalid_argument", f"unknown argument(s) for {name}: {unknown[:10]}"
            )
        if self._late is not None:
            if self._late.is_alive():
                return self._tool_error(
                    SERVER_BUSY,
                    "an earlier call that exceeded the time limit is still running; retry "
                    "later, or restart the server if it never finishes",
                )
            self._late = None
        outcome = _Outcome()
        worker = threading.Thread(
            target=self._run_tool,
            args=(name, arguments, outcome),
            name=WORKER_THREAD_NAME,
            daemon=True,
        )
        worker.start()
        worker.join(self._call_timeout)
        if worker.is_alive():
            # Fail closed: whatever the call returns later is never sent.
            self._late = worker
            with outcome.lock:
                outcome.abandoned = True
                ended_meanwhile = outcome.finished
            if ended_meanwhile:
                _log_late_failure(name, outcome.error)
            _log.warning(
                "mcp_evidence_tool_timeout: tool %s exceeded %g s", name, self._call_timeout
            )
            return self._tool_error(
                CALL_TIMEOUT,
                f"{name} did not finish within {self._call_timeout:g} s and its result "
                "was discarded; the operator can raise --call-timeout",
            )
        exc = outcome.error
        if isinstance(exc, EvidenceToolError):
            return self._tool_error(exc.code, exc.message)
        if exc is not None or outcome.payload is None:
            # Fail closed: an error, never a partial "valid" result.
            failure = exc if exc is not None else RuntimeError("no result")
            _log_failure("mcp_evidence_tool_failed", failure, tool=name)
            return self._tool_error(
                TOOL_INTERNAL_ERROR,
                f"the tool failed ({type(failure).__name__}); see server log",
            )
        return self._tool_result(outcome.payload, is_error=False)

    def _run_tool(self, name: str, arguments: dict[str, Any], outcome: _Outcome) -> None:
        """Run one tool on the worker thread; record its result or exception."""
        try:
            if name == "list_capsules":
                outcome.payload = self._scope.list_capsules(
                    arguments.get("root"), arguments.get("cursor"), arguments.get("limit")
                )
            elif name == "get_capsule_summary":
                outcome.payload = self._scope.get_capsule_summary(
                    arguments.get("capsule"), arguments.get("root")
                )
            elif name == "diff_capsules":
                outcome.payload = self._scope.diff_capsules(
                    arguments.get("capsule_a"),
                    arguments.get("capsule_b"),
                    arguments.get("root_a"),
                    arguments.get("root_b"),
                )
            elif name == "get_capsule_lineage":
                outcome.payload = self._scope.get_capsule_lineage(
                    arguments.get("capsule"),
                    arguments.get("root"),
                    arguments.get("cursor"),
                    arguments.get("limit"),
                )
            elif name == "replay_support":
                outcome.payload = self._scope.replay_support(
                    arguments.get("capsule"), arguments.get("root")
                )
            elif name == "verify_bundle":
                outcome.payload = self._scope.verify_bundle(
                    arguments.get("bundle"), arguments.get("root")
                )
            else:
                outcome.payload = self._scope.verify_capsule(
                    arguments.get("capsule"), arguments.get("root")
                )
        except BaseException as exc:  # handed to the session thread, which decides
            outcome.error = exc
        finally:
            with outcome.lock:
                outcome.finished = True
                abandoned = outcome.abandoned
            if abandoned:
                _log_late_failure(name, outcome.error)

    def _tool_error(self, code: str, message: str) -> dict[str, Any]:
        return self._tool_result({"error": {"code": code, "message": message}}, is_error=True)

    def _tool_result(self, payload: dict[str, Any], *, is_error: bool) -> dict[str, Any]:
        # ensure_ascii: a lone surrogate (a non-UTF-8 file name, a YAML escape)
        # is written as a \u escape instead of failing to encode.
        text = json.dumps(payload, sort_keys=True, ensure_ascii=True, allow_nan=False)
        if len(text.encode("utf-8")) > MAX_RESPONSE_BYTES:
            payload = {
                "error": {
                    "code": RESPONSE_TOO_LARGE,
                    "message": f"the result exceeds {MAX_RESPONSE_BYTES} bytes; ask for a "
                    "smaller page",
                }
            }
            text = json.dumps(payload, sort_keys=True)
            is_error = True
        return {
            "content": [{"type": "text", "text": text}],
            "isError": is_error,
            "structuredContent": payload,
        }


#: Innermost frames named when a failure is logged.
_LOGGED_FRAMES: Final[int] = 8


def _log_failure(event: str, exc: BaseException, *, tool: str | None = None) -> None:
    """Log an unexpected failure by type and location, never by message.

    An exception's text can quote what it failed on: a capsule's content, a
    secret, an absolute path. An MCP host commonly keeps a server's stderr in
    its own logs, so the server logs the exception type and the innermost
    frames as ``file.py:line:function`` (base names, so no install path
    either), which is enough to find the fault and carries no data.
    """
    frames = [
        f"{os.path.basename(frame.filename)}:{frame.lineno}:{frame.name}"
        for frame in traceback.extract_tb(exc.__traceback__)[-_LOGGED_FRAMES:]
    ]
    _log.error(
        "%s: %s%s at %s",
        event,
        type(exc).__name__,
        f" in tool {tool}" if tool else "",
        " > ".join(frames) or "?",
    )


def _drain_line(stream: BinaryIO) -> None:
    """Discard the rest of an over-long line, in bounded chunks."""
    while True:
        chunk = stream.readline(MAX_MESSAGE_BYTES)
        if not chunk or chunk.endswith(b"\n"):
            return


def _parse(raw: bytes) -> tuple[object, dict[str, Any] | None]:
    """One line as a JSON value, or the error response that refuses it."""
    try:
        return json.loads(raw), None
    except (ValueError, UnicodeError):
        return None, _error(None, PARSE_ERROR, "parse error: not a JSON value")
    except RecursionError:
        return None, _error(None, PARSE_ERROR, "parse error: JSON nested too deeply")


#: A request id with its type, so the string "1" does not name the integer 1.
_RequestKey = tuple[type, object]


def _request_key(value: object) -> _RequestKey | None:
    return (type(value), value) if _valid_id(value) else None


@dataclass(eq=False)
class _Inbound:
    """One line read from the client, waiting to be handled."""

    message: object = None
    #: The answer already decided for a line that could not be read.
    refusal: dict[str, Any] | None = None
    #: The id a cancellation would name; None for what cannot be cancelled.
    key: _RequestKey | None = None
    cancelled: bool = False


class _Inbox:
    """The bounded queue between the thread reading stdin and the one answering.

    ``_pending`` holds every cancellable request read and not yet answered; it
    and ``_Inbound.cancelled`` change under ``_lock`` only.
    """

    def __init__(self) -> None:
        self._queue: queue.Queue[_Inbound | None] = queue.Queue(maxsize=REQUEST_QUEUE_SIZE)
        self._lock = threading.Lock()
        self._pending: list[_Inbound] = []
        self._failure: BaseException | None = None

    def read(self, stdin: BinaryIO) -> None:
        """Reader thread: queue every line until EOF, applying cancellations at once."""
        try:
            while line := stdin.readline(MAX_MESSAGE_BYTES + 1):
                if len(line) > MAX_MESSAGE_BYTES and not line.endswith(b"\n"):
                    _drain_line(stdin)
                    too_large = f"message larger than {MAX_MESSAGE_BYTES} bytes"
                    self._queue.put(_Inbound(refusal=_error(None, INVALID_REQUEST, too_large)))
                elif line.strip():
                    self._accept(line)
        except BaseException as exc:  # handed to the session thread, which raises it
            self._failure = exc
        finally:
            self._queue.put(None)

    def _accept(self, line: bytes) -> None:
        try:
            message, refusal = _parse(line)
        except Exception as exc:  # no input line can end the session
            _log.error("mcp_evidence_line_failed", extra={"error": type(exc).__name__})
            message = None
            refusal = _error(None, INTERNAL_ERROR, f"internal error ({type(exc).__name__})")
        item = _Inbound(message=message, refusal=refusal)
        if isinstance(message, dict) and message.get("jsonrpc") == "2.0":
            method = message.get("method")
            if method == _CANCELLED_METHOD and "id" not in message:
                self._cancel(message.get("params"))
                return
            if isinstance(method, str) and method != "initialize":
                item.key = _request_key(message.get("id"))
        if item.key is not None:
            with self._lock:
                self._pending.append(item)
        self._queue.put(item)

    def _cancel(self, params: object) -> None:
        """Mark what *params* names; an unknown or malformed reference is ignored."""
        key = _request_key(params.get("requestId")) if isinstance(params, dict) else None
        if key is None:
            return
        with self._lock:
            for item in self._pending:
                if item.key == key:
                    item.cancelled = True

    def next(self) -> _Inbound | None:
        """The next line in the order received, or None at the end of input."""
        item = self._queue.get()
        if item is None and self._failure is not None:
            raise self._failure
        return item

    def settle(self, item: _Inbound) -> bool:
        """Close *item* to cancellation; False if it was cancelled first."""
        with self._lock:
            if item.key is not None:
                self._pending.remove(item)
            return not item.cancelled


def serve(
    scope: EvidenceScope,
    stdin: BinaryIO,
    stdout: BinaryIO,
    *,
    call_timeout: float = DEFAULT_CALL_TIMEOUT_SECONDS,
) -> int:
    """Answer newline-delimited JSON-RPC from *stdin* on *stdout* until EOF. Returns 0."""
    server = EvidenceServer(scope, call_timeout=call_timeout)
    inbox = _Inbox()
    threading.Thread(
        target=inbox.read, args=(stdin,), name=_READER_THREAD_NAME, daemon=True
    ).start()
    while (item := inbox.next()) is not None:
        response = item.refusal
        # A request cancelled while it was queued is never run.
        if response is None and not item.cancelled:
            response = _handle_safely(server, item.message)
        if inbox.settle(item) and response is not None:
            stdout.write(_encode(response))
            stdout.flush()
    return 0


def _handle_safely(server: EvidenceServer, message: object) -> dict[str, Any] | None:
    """``server.handle_message``, but no input can end the session."""
    try:
        return server.handle_message(message)
    except Exception as exc:  # last resort; handle_message already catches per request
        _log.error("mcp_evidence_line_failed", extra={"error": type(exc).__name__})
        return _error(None, INTERNAL_ERROR, f"internal error ({type(exc).__name__})")


def _encode(response: dict[str, Any]) -> bytes:
    """One response line. ASCII-only JSON, so a lone surrogate echoed from the
    request (a ``method`` name, say) cannot raise while encoding."""
    try:
        data = json.dumps(response, ensure_ascii=True, separators=(",", ":"))
    except (ValueError, TypeError, RecursionError) as exc:
        _log.error("mcp_evidence_encode_failed", extra={"error": type(exc).__name__})
        data = json.dumps(
            _error(None, INTERNAL_ERROR, "internal error (response not encodable)"),
            separators=(",", ":"),
        )
    return data.encode("ascii") + b"\n"


#: The program name in usage and error lines when run as a module.
_DEFAULT_PROG: Final[str] = "python -m novafabric.mcp.evidence_server"


def _parser(prog: str = _DEFAULT_PROG) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog,
        description=(
            "Read-only MCP evidence server over stdio (experimental). Lists, summarizes "
            "and verifies the Run Capsules directly under the --scope directories. "
            "Never writes, never runs a subprocess, never opens the network, never "
            "returns prompt or response content."
        ),
    )
    parser.add_argument(
        "--scope",
        action="append",
        required=True,
        metavar="DIR",
        help=(
            "A directory whose direct child directories are capsules (for example "
            "~/.novafabric/capsules, where nova capture writes by default). Repeat for "
            "more than one (at most 16). Required: there is no default scope."
        ),
    )
    parser.add_argument(
        "--call-timeout",
        type=_call_timeout_arg,
        default=DEFAULT_CALL_TIMEOUT_SECONDS,
        metavar="SECONDS",
        help=(
            "Wall-clock limit of one tool call, in seconds (default "
            f"{DEFAULT_CALL_TIMEOUT_SECONDS:g}, at most {MAX_CALL_TIMEOUT_SECONDS:g}). A call "
            "over the limit is answered with a 'timeout' error and its result is discarded."
        ),
    )
    return parser


def _call_timeout_arg(text: str) -> float:
    """argparse type for ``--call-timeout``."""
    try:
        return _check_call_timeout(float(text))
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"must be a number of seconds, more than 0 and at most {MAX_CALL_TIMEOUT_SECONDS:g}"
        ) from exc


def _own_stdin() -> BinaryIO:
    """A stream over the process's stdin that is not ``sys.stdin``.

    The session can end (the client closed stdout) while the reader thread is
    still blocked on input; blocked on ``sys.stdin``, that thread holds a lock
    interpreter shutdown needs, and Python aborts.
    """
    try:
        return open(sys.stdin.fileno(), "rb", closefd=False)
    except (OSError, ValueError):  # stdin replaced by an object with no descriptor
        return sys.stdin.buffer


def main(argv: list[str] | None = None, *, prog: str = _DEFAULT_PROG) -> int:
    """Entry point for ``python -m novafabric.mcp.evidence_server`` and ``nova mcp serve``.

    *prog* only changes the program name in usage and error lines; parsing and
    validation are the same for both launchers.
    """
    args = _parser(prog).parse_args(argv)
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    try:
        scope = EvidenceScope.from_paths(args.scope)
    except ScopeError as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 2
    try:
        return serve(scope, _own_stdin(), sys.stdout.buffer, call_timeout=args.call_timeout)
    except (BrokenPipeError, KeyboardInterrupt):
        return 0


if __name__ == "__main__":  # pragma: no cover - exercised through a subprocess test
    raise SystemExit(main())
