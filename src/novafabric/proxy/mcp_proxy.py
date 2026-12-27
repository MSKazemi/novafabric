"""Transparent MCP proxy (ADR-0015 §Secondary capture path).

Two transport modes:

* **stdio** — spawns an upstream MCP server as a subprocess, forwards
  newline-delimited JSON-RPC 2.0 between client and upstream over pipes.
  Shipped in v0.5.x.
* **HTTP** — listens on a TCP port, forwards HTTP POST + SSE between
  client and an upstream HTTP MCP server. Shipped in v0.6.3 (C-3.4).
  SSE responses are aggregated into one ``tool-calls.jsonl`` record per
  ``tools/call`` (per the C-3.4 design call: aggregated, not per-chunk). The
  listener relays an SSE answer to the client as it arrives, so progress
  notifications and the response are not held back until the server closes the
  stream; a JSON answer is sent whole. Request and response headers
  (``Mcp-Session-Id``, ``Authorization``, ``MCP-Protocol-Version``,
  ``WWW-Authenticate``) cross the proxy.

Every ``tools/call`` request that receives a matching response is recorded
as one ``tool-calls.jsonl`` entry in the active capsule, regardless of
which transport was used. The record schema is identical;
``extensions.io.novafabric.transport_kind`` tells consumers which path
fired (``"stdio"`` or ``"http"``).

Design constraints (apply to both modes):

* **Byte fidelity** for stdio; body fidelity (not chunk timing) for HTTP. The proxy
  parses for inspection only; it never re-serializes the bodies it forwards.
* **No buffering of streamed bodies on the forward path** — stdio pumps, and the
  HTTP listener's SSE relay, pass bytes on as they arrive. An HTTP JSON answer is
  read whole first, and :meth:`MCPHttpProxy.serve_one_request_for_test` buffers.
* **Stdlib + httpx only.** httpx is already a runtime dep; no new deps.

The HTTP listener is for MCP clients, not web pages: a request whose ``Host`` or
``Origin`` a browser page could have produced is refused with 403
(:func:`novafabric.proxy._relay.browser_refusal`).

The input an ``input_required`` answer asks for, and the client's responses to
it, get exchange records of their own (:mod:`novafabric.mcp.exchanges`).

Still out of scope: call records for ``resources/read`` and ``prompts/get``,
server-initiated ``sampling/createMessage`` and ``elicitation/create`` (older
revisions), multi-upstream routing, auth, message rewriting.
"""
from __future__ import annotations

import io
import json
import logging
import socket
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import IO, TYPE_CHECKING, Any, TypeGuard

from novafabric.capture._mcp_offer import (
    UNKNOWN_DEFINITION,
    ToolOffers,
    describes_session,
    identity_text,
    server_identity,
)
from novafabric.capture._tool_codec import MCP_TOOL_DEFINITION_EXT, RECORD_TRUNCATED_EXT
from novafabric.capture._ulid import new_ulid
from novafabric.capture.hooks._fail_open import note_capture_failure
from novafabric.capture.hooks._mcp import mcp_tool_error
from novafabric.mcp.exchanges import (
    ExchangeTracker,
    carries_typed_values,
    omit_error_text,
    omit_typed_values,
)
from novafabric.proxy import _bounded
from novafabric.proxy._bounded import Answer, BoundedMessage
from novafabric.proxy._hangup import HangupWatch, UpstreamAbort
from novafabric.proxy._relay import (
    HandlerSink,
    QuietHangUp,
    ResponseSink,
    browser_refusal,
    read_request_body,
)
from novafabric.proxy._stop import STOP_DRAIN_SECONDS as _STOP_DRAIN_SECONDS
from novafabric.proxy._stop import StopSignals as _StopSignals
from novafabric.proxy._url import failure_text, redacted_url, upstream_url_error
from novafabric.proxy.api_proxy import (
    _CONNECT_TIMEOUT_S,
    _filter_forwarded_headers,
    _filter_response_headers,
)

_log = logging.getLogger(__name__)

#: How long the stdio proxy waits, after the upstream server has exited, for its last
#: responses to be forwarded and recorded.
_DRAIN_SECONDS = 10.0

#: ``tools/list`` requests remembered while they are open.
_MAX_LISTINGS = 1000

#: Bytes of a stdio line read, and forwarded, at a time.
_PIECE_BYTES = 64 * 1024


def _new_tracker() -> ExchangeTracker:
    return ExchangeTracker()

if TYPE_CHECKING:
    import httpx

    from novafabric.capture.capsule import CapsuleWriter


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


@dataclass
class _PendingCall:
    method: str
    name: str
    arguments: dict[str, Any]
    request_envelope: dict[str, Any]
    started_at: str
    t0: float
    truncated: bool = False
    #: The request held what a person typed, so its error text is not stored.
    typed: bool = False
    #: Its place among the listings asked for, which says what it was offered.
    ticket: int = 0


@dataclass
class _ServerIdentity:
    name: str = "unknown"
    version: str = "unknown"
    protocol_version: str = "unknown"


@dataclass
class _ProxyState:
    pending: dict[str, _PendingCall] = field(default_factory=dict)
    server: _ServerIdentity = field(default_factory=_ServerIdentity)
    #: What a call's result named: it may be a server behind this one.
    answered: _ServerIdentity = field(default_factory=_ServerIdentity)
    lock: threading.Lock = field(default_factory=threading.Lock)
    #: The tool definitions offered. HTTP clients share it, as they share
    #: ``server``. Locks internally.
    offers: ToolOffers = field(default_factory=ToolOffers)
    #: Ticket by id of the open ``tools/list`` requests (stdio).
    listings: dict[str, int] = field(default_factory=dict)
    #: SEP-2322 round-trip grouping (NF-038 R3/R4). Guarded by ``lock`` above
    #: rather than locking internally — a second lock would be a second place
    #: for the locking to be wrong.
    exchanges: "ExchangeTracker" = field(default_factory=lambda: _new_tracker())


class MCPProxy:
    """Transparent MCP stdio proxy.

    Parameters
    ----------
    upstream_cmd:
        Command line to spawn the upstream MCP server. ``stdin``/``stdout`` of
        this subprocess are piped; ``stderr`` is inherited so server logs
        remain visible to the user.
    writer:
        Already-opened :class:`CapsuleWriter` whose directory is the active
        capsule. The proxy only appends to ``tool-calls.jsonl``.
    parent_span_id:
        16-char hex span id used as ``parent_span_id`` in emitted records.
    client_in / client_out:
        Binary streams for the parent agent. In production these are the
        proxy process's own ``sys.stdin.buffer`` and ``sys.stdout.buffer``.
        Tests pass ``BytesIO``-like objects.
    """

    def __init__(
        self,
        *,
        upstream_cmd: list[str],
        writer: "CapsuleWriter",
        parent_span_id: str,
        client_in: IO[bytes],
        client_out: IO[bytes],
    ) -> None:
        if not upstream_cmd:
            raise ValueError("upstream_cmd must not be empty")
        self._upstream_cmd = upstream_cmd
        self._writer = writer
        self._parent_span_id = parent_span_id
        self._client_in = client_in
        self._client_out = client_out
        self._state = _ProxyState()
        #: A line read from the server is not yet forwarded and recorded.
        self._s2c_busy = False

    def run(self) -> int:
        """Spawn upstream, run pumps until either side closes, return exit code."""
        proc = subprocess.Popen(  # noqa: S603 — caller controls upstream_cmd
            self._upstream_cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=None,
            bufsize=0,
        )
        assert proc.stdin is not None and proc.stdout is not None

        c2s = threading.Thread(
            target=self._pump_client_to_server,
            args=(proc.stdin,),
            name="nova-mcp-proxy-c2s",
            daemon=True,
        )
        s2c = threading.Thread(
            target=self._pump_server_to_client,
            args=(proc.stdout,),
            name="nova-mcp-proxy-s2c",
            daemon=True,
        )
        c2s.start()
        s2c.start()

        with _StopSignals() as signals:
            try:
                return signals.wait(proc)
            finally:
                try:
                    proc.stdin.close()
                except Exception:
                    pass
                stopped = bool(signals.received)
                # Stopped, the client is usually still connected, so this pump is
                # blocked reading it and would only use up the time left.
                c2s.join(timeout=0.0 if stopped else 1.0)
                s2c.join(timeout=_STOP_DRAIN_SECONDS if stopped else _DRAIN_SECONDS)
                if s2c.is_alive() and self._s2c_busy:
                    # A pending call's response may be the one in hand or still in
                    # the pipe, so none of them can be called unanswered.
                    note_capture_failure(
                        "mcp-proxy",
                        "tool-calls",
                        TimeoutError("server responses were still being recorded at exit"),
                    )
                else:
                    # Also when the pump is alive but idle: something else (a child of
                    # the server) holds the pipe open and no response is coming.
                    self._record_unanswered()

    # ------------------------------------------------------------------ pumps

    def _pump_client_to_server(self, server_stdin: IO[bytes]) -> None:
        client_in = self._client_in
        if isinstance(client_in, io.BufferedReader):
            # This thread is usually still blocked here when the process exits. On
            # ``sys.stdin.buffer`` it would hold that buffer's lock, and CPython then
            # aborts at shutdown instead of returning the server's exit code.
            client_in = io.BufferedReader(client_in.raw)
        try:
            line = BoundedMessage()
            pending_line = False
            while True:
                piece = client_in.readline(_PIECE_BYTES)
                complete = piece.endswith(b"\n") or len(piece) < _PIECE_BYTES
                if piece:
                    self._inspect_fail_open(line.feed, piece)
                    pending_line = True
                if pending_line and complete:
                    # Noted before its end is sent: a fast server can answer before a
                    # later inspection ran, and the response then found no pending call.
                    self._inspect_fail_open(self._inspect_client_message, line)
                    line, pending_line = BoundedMessage(), False
                if not piece:
                    return
                try:
                    server_stdin.write(piece)
                    server_stdin.flush()
                except (OSError, ValueError):
                    return
        finally:
            try:
                server_stdin.close()
            except Exception:
                pass

    def _pump_server_to_client(self, server_stdout: IO[bytes]) -> None:
        if isinstance(server_stdout, io.RawIOBase):
            # ``readline`` of an unbuffered pipe makes one system call per byte: an
            # answer of a few megabytes took seconds.
            server_stdout = io.BufferedReader(server_stdout)
        client_gone = False
        line = BoundedMessage()
        pending_line = False
        while True:
            piece = server_stdout.readline(_PIECE_BYTES)
            if piece:
                self._s2c_busy = True
                if not client_gone:
                    try:
                        self._client_out.write(piece)
                        self._client_out.flush()
                    except (OSError, ValueError):
                        # Keep reading: an unread pipe blocks the server, which then
                        # never exits, and what it still answers belongs in the capsule.
                        client_gone = True
                self._inspect_fail_open(line.feed, piece)
                pending_line = True
            complete = piece.endswith(b"\n") or len(piece) < _PIECE_BYTES
            if pending_line and complete:
                self._s2c_busy = True
                self._inspect_fail_open(self._inspect_server_message, line)
                line, pending_line = BoundedMessage(), False
            self._s2c_busy = False
            if not piece:
                return

    @staticmethod
    def _inspect_fail_open(inspect: Callable[[Any], None], raw: Any) -> None:
        """Run one inspection without letting it stop the pump (review capture-runners-12).

        An inspector that raised — a capsule write refused with ENOSPC, say — used to
        escape the pump thread, so every later
        message was silently dropped and the client hung on its next call. A recording
        failure costs that record, never the user's session.
        """
        try:
            inspect(raw)
        except Exception as exc:
            note_capture_failure("mcp-proxy", "tool-calls", exc)

    # ------------------------------------------------------------ inspection

    def _inspect_client_message(self, line: bytes | BoundedMessage) -> None:
        parsed, truncated = _read_line(line)
        for msg in _messages(parsed):
            self._inspect_one(
                lambda m: self._note_client_message(m, truncated=truncated), msg
            )

    def _note_client_message(self, msg: dict[str, Any], *, truncated: bool) -> None:
        # NF-038 R3/R4: capture the client's inputResponses before the
        # tools/call filter below, which would otherwise drop them.
        if not truncated:
            self._capture_elicitation(msg, direction="client_to_server")
        method = msg.get("method")
        rpc_id = msg.get("id")
        if rpc_id is not None and method == "tools/list":
            ticket = self._state.offers.ask(first=_is_first_page(msg))
            with self._state.lock:
                if len(self._state.listings) >= _MAX_LISTINGS:
                    del self._state.listings[next(iter(self._state.listings))]
                self._state.listings[_id_key(rpc_id)] = ticket
        if rpc_id is None or method != "tools/call":
            return
        params = msg.get("params") or {}
        name = params.get("name") if isinstance(params, dict) else None
        arguments = params.get("arguments") if isinstance(params, dict) else {}
        if not isinstance(name, str):
            return
        if not isinstance(arguments, dict):
            arguments = {}
        call = _PendingCall(
            method=method,
            name=name,
            arguments=arguments,
            request_envelope=omit_typed_values(msg),
            started_at=_now(),
            t0=time.monotonic(),
            truncated=truncated,
            typed=carries_typed_values(msg),
            ticket=self._state.offers.ticket(),
        )
        self._state.offers.prepare(name, before=call.ticket)
        key = _id_key(rpc_id)
        with self._state.lock:
            displaced = self._state.pending.pop(key, None)
            self._state.pending[key] = call
        if displaced is not None:
            # The client reused the id of a call still open: no later response
            # can be told apart, so the earlier call is recorded now.
            self._record_no_response(
                displaced, "the client reused this request id before a response arrived"
            )

    def _inspect_server_message(self, line: bytes | BoundedMessage) -> None:
        parsed, truncated = _read_line(line)
        for msg in _messages(parsed):
            self._inspect_one(
                lambda m: self._note_server_message(m, truncated=truncated), msg
            )

    @staticmethod
    def _inspect_one(
        inspect: Callable[[dict[str, Any]], None], msg: dict[str, Any]
    ) -> None:
        """Fail-open per message: one that cannot be recorded must not cost the
        other messages of its batch."""
        try:
            inspect(msg)
        except Exception as exc:  # noqa: BLE001 - noted; the pump goes on
            note_capture_failure("mcp-proxy", "tool-calls", exc)

    def _note_server_message(self, msg: dict[str, Any], *, truncated: bool) -> None:
        # NF-038 R3/R4: what an input_required answer asks for. Before the
        # pending-response path below, so the request legs precede the call record.
        if not truncated:
            self._capture_elicitation(msg, direction="server_to_client")
        rpc_id = msg.get("id")
        # A request the server sends the client numbers its ids on its own, so it
        # can carry a pending call's id: it is not that call's response.
        if rpc_id is None or "method" in msg or not ("result" in msg or "error" in msg):
            return
        if "result" in msg and isinstance(msg.get("result"), dict):
            self._maybe_capture_initialize(msg["result"])
        with self._state.lock:
            listed = self._state.listings.pop(_id_key(rpc_id), None)
        if listed is not None:
            _note_offer(self._state, listed, msg.get("result"), truncated=truncated)
        with self._state.lock:
            pending = self._pop_pending(rpc_id)
        if pending is None:
            return
        finished_at = _now()
        duration_ms = int((time.monotonic() - pending.t0) * 1000)
        record = self._build_record(
            pending=pending,
            response_envelope=msg,
            finished_at=finished_at,
            duration_ms=duration_ms,
        )
        _mark_truncated(record, request=pending.truncated, response=truncated)
        self._writer.append_tool_call(record)

    def _pop_pending(self, rpc_id: Any) -> _PendingCall | None:
        """The call *rpc_id* answers; the caller holds the state lock.

        ``1`` and ``"1"`` are different ids. A server that answers ``"42"`` to
        ``42`` is still matched when only one open call reads that way.
        """
        exact = self._state.pending.pop(_id_key(rpc_id), None)
        if exact is not None:
            return exact
        close = [
            key for key, call in self._state.pending.items()
            if str(call.request_envelope.get("id")) == str(rpc_id)
        ]
        return self._state.pending.pop(close[0]) if len(close) == 1 else None

    def _record_unanswered(self) -> None:
        """Record every ``tools/call`` still without a response when the session ends:
        the server exited or crashed, or never answered a cancelled call. The call
        was sent and may have acted, so it must not vanish from the capsule."""
        with self._state.lock:
            unanswered = list(self._state.pending.values())
            self._state.pending.clear()
        for pending in unanswered:
            self._record_no_response(
                pending, "the session ended without the response to this request"
            )

    def _record_no_response(self, pending: _PendingCall, message: str) -> None:
        try:
            record = self._build_record(
                pending=pending,
                response_envelope={},
                finished_at=_now(),
                duration_ms=int((time.monotonic() - pending.t0) * 1000),
            )
            record["status"] = "error"
            record["error"] = {"type": "NoResponse", "message": message, "traceback_ref": None}
            _mark_truncated(record, request=pending.truncated, response=False)
            self._writer.append_tool_call(record)
        except Exception as exc:  # noqa: BLE001 - noted; the exit code still returns
            note_capture_failure("mcp-proxy", "tool-calls", exc)

    def _capture_elicitation(self, msg: dict[str, Any], *, direction: str) -> None:
        """Record the exchange legs *msg* gives rise to, if any (NF-038 R3–R5)."""
        _capture_legs(self._state, self._writer, (msg, direction))

    def _maybe_capture_initialize(self, result: dict[str, Any]) -> None:
        _note_identity(self._state, result)
        proto = identity_text(result.get("protocolVersion"))
        if proto is not None:
            with self._state.lock:
                self._state.server.protocol_version = proto
            # R10: note an unfamiliar version but keep forwarding — refusing
            # would break a working client to protect a secondary guarantee.
            from novafabric.mcp.exchanges import protocol_version_note

            note = protocol_version_note(proto)
            if note:
                import logging

                logging.getLogger(__name__).warning("%s", note)

    # ------------------------------------------------------------ recording

    def _build_record(
        self,
        *,
        pending: _PendingCall,
        response_envelope: dict[str, Any],
        finished_at: str,
        duration_ms: int,
    ) -> dict[str, Any]:
        server = _record_identity(self._state, response_envelope.get("result"))
        is_error = "error" in response_envelope
        if pending.typed:
            response_envelope = omit_error_text(response_envelope)
        record: dict[str, Any] = {
            "schema_version": "0.1.0",
            "tool_call_id": new_ulid(),
            "parent_span_id": self._parent_span_id,
            "started_at": pending.started_at,
            "finished_at": finished_at,
            "duration_ms": duration_ms,
            "tool_name": pending.name,
            "tool_version": "unknown",
            "tool_provider": f"mcp://{server.name}",
            "transport": "mcp",
            "mutates": False,
            "mutation_class": "unknown",
            "arguments": pending.arguments,
            "arguments_schema_ref": None,
            "result": None,
            "result_schema_ref": None,
            "status": "error" if is_error else "success",
            "agent_call_id": None,
            "mcp": {
                "server_name": server.name,
                "server_version": server.version,
                "method": pending.method,
                "request_id": str(pending.request_envelope.get("id", "")),
                "envelope": pending.request_envelope,
                "response_envelope": response_envelope,
            },
            "extensions": {
                "io.novafabric.capture_method": "proxy",
                "io.novafabric.mcp_protocol_version": server.protocol_version,
                MCP_TOOL_DEFINITION_EXT: self._state.offers.digest(
                    pending.name, before=pending.ticket
                ),
            },
        }
        if is_error:
            record["error"] = _jsonrpc_error(response_envelope.get("error"))
        else:
            result = response_envelope.get("result")
            if isinstance(result, dict):
                record["result"] = result
                _mark_tool_error(record, result)
        return record


def _note_identity(state: _ProxyState, result: Any) -> None:
    """Remember the server name and version *result* gives, whichever way it does."""
    name, version = server_identity(result)
    with state.lock:
        target = state.server if describes_session(result) else state.answered
        if name is not None:
            target.name = name
        if version is not None:
            target.version = version


def _record_identity(state: _ProxyState, result: Any) -> _ServerIdentity:
    """The server a call's record names: the session's, which replay compares with;
    else what *result* says; else what an earlier answer did."""
    said_name, said_version = server_identity(result)
    with state.lock:
        held, earlier = state.server, state.answered
        return _ServerIdentity(
            name=held.name if held.name != "unknown" else said_name or earlier.name,
            version=held.version if held.version != "unknown"
            else said_version or earlier.version,
            protocol_version=held.protocol_version,
        )


def _note_offer(state: _ProxyState, ticket: int, result: Any, *, truncated: bool) -> None:
    """Remember the tool definitions of a ``tools/list`` *result*.

    One over the recording limit was not read, so what it offers is not known, and an
    earlier digest may be stale: every tool reads ``unknown`` until the next listing.
    """
    state.offers.note(ticket, None if truncated else result)


def _capture_legs(
    state: _ProxyState, writer: "CapsuleWriter", *messages: tuple[dict[str, Any], str]
) -> None:
    """Record the exchange legs of ``(message, direction)`` pairs, seen in order.

    The pairs are observed under one lock, so two HTTP clients that reuse an id
    cannot cross a request with each other's answer. Fail-open like the rest of the
    proxy: the user's MCP session matters more than our evidence of it.
    """
    try:
        with state.lock:
            records = [
                record
                for msg, direction in messages
                for record in state.exchanges.observe_all(
                    msg, direction=direction,
                    protocol_version=state.server.protocol_version,
                )
            ]
        for record in records:
            writer.append_tool_call(record)
    except Exception as exc:  # noqa: BLE001 — capture must not break the proxy
        note_capture_failure("mcp-proxy", "tool-calls", exc)


def _jsonrpc_error(err: Any) -> dict[str, Any]:
    """The record's ``error`` for a response carrying *err*, of whatever type: a peer
    that sends ``"error": "invalid_token"`` must not cost the record of its call."""
    message = err.get("message", "") if isinstance(err, dict) else err
    return {
        "type": "JsonRpcError",
        "message": str(message if message is not None else ""),
        "traceback_ref": None,
    }


def _mark_tool_error(record: dict[str, Any], result: dict[str, Any]) -> None:
    """A failed (``isError``), unfinished (``input_required``, ``task``) or unknown
    (``resultType``) result is not a success."""
    tool_error = mcp_tool_error(result)
    if tool_error is not None:
        record["status"] = "error"
        record["error"] = tool_error


def _mark_truncated(record: dict[str, Any], *, request: bool, response: bool) -> None:
    """Say which oversized message the record omits, and drop what stands in for it."""
    parts = [name for name, cut in (("request", request), ("response", response)) if cut]
    if not parts:
        return
    if request:
        record["arguments"] = {}
    if response:
        record["result"] = None
        record["mcp"]["response_envelope"] = {}
        if record.get("error", {}).get("type") == "JsonRpcError":
            record["error"]["message"] = "the error was over the recording limits"
    record["extensions"][RECORD_TRUNCATED_EXT] = ",".join(parts)


def _is_initialize(msg: Any) -> bool:
    return isinstance(msg, dict) and msg.get("method") == "initialize"


def _is_tools_list(msg: Any) -> bool:
    return isinstance(msg, dict) and msg.get("method") == "tools/list"


def _is_first_page(msg: dict[str, Any]) -> bool:
    """Whether a ``tools/list`` request asks for the start of the list: no cursor."""
    params = msg.get("params")
    return not isinstance(params, dict) or params.get("cursor") is None


def _is_tools_call(msg: Any) -> bool:
    return (
        isinstance(msg, dict)
        and msg.get("method") == "tools/call"
        and msg.get("id") is not None
    )


def _is_read(msg: Any) -> bool:
    """True for a request whose answer the HTTP proxy reads, not only relays."""
    return _is_tools_call(msg) or _is_initialize(msg) or _is_tools_list(msg)


def _id_key(rpc_id: Any) -> str:
    """A JSON-RPC id with its type kept: ``1`` and ``"1"`` differ."""
    return json.dumps(rpc_id, sort_keys=True)


def _read_line(line: bytes | BoundedMessage) -> tuple[Any, bool]:
    """``(parsed, truncated)`` of a line, held whole or as it was read piece by piece."""
    return (_bounded.parse(line), False) if isinstance(line, bytes) else line.value()


def _messages(parsed: Any) -> list[dict[str, Any]]:
    """The JSON-RPC messages of one line or body: one object, or a batch (an array,
    allowed by MCP 2025-03-26). Anything else holds none."""
    items = parsed if isinstance(parsed, list) else [parsed]
    return [item for item in items if isinstance(item, dict)]


# ── HTTP/SSE transport (C-3.4) ───────────────────────────────────────────────
#
# Listens on a TCP port; forwards HTTP POST + SSE between client and an
# upstream MCP HTTP server. SSE responses are aggregated into one
# tool-calls.jsonl record per tools/call (per the design committed in
# v0.6.2 release notes).


def _parse_http_request(raw: bytes) -> Any:
    """:func:`novafabric.proxy._bounded.parse` for the HTTP listener, where nothing else catches.

    JSON too deeply nested, or with an integer longer than Python converts, is
    still the client's message: it is forwarded, and noted as not recorded.
    """
    try:
        return _bounded.parse(raw)
    except (ValueError, RecursionError) as exc:
        note_capture_failure("mcp-proxy", "tool-calls", exc)
        return None


def _record_from_http_call(
    *,
    request_envelope: dict[str, Any],
    response_envelope: dict[str, Any],
    started_at: str,
    finished_at: str,
    duration_ms: int,
    parent_span_id: str,
    server: "_ServerIdentity",
    streamed: bool,
    chunk_count: int,
    definition: str = UNKNOWN_DEFINITION,
) -> dict[str, Any]:
    """Build a tool-call record from an HTTP-mode tools/call exchange.

    Schema-identical to stdio-mode records except for the
    ``extensions.io.novafabric.transport_kind`` and the optional
    ``extensions.io.novafabric.streaming`` block.
    """
    method = request_envelope.get("method", "tools/call")
    params = request_envelope.get("params") or {}
    name = ""
    arguments: dict[str, Any] = {}
    if isinstance(params, dict):
        if isinstance(params.get("name"), str):
            name = params["name"]
        if isinstance(params.get("arguments"), dict):
            arguments = params["arguments"]
    is_error = "error" in response_envelope
    if carries_typed_values(request_envelope):
        response_envelope = omit_error_text(response_envelope)
    record: dict[str, Any] = {
        "schema_version": "0.1.0",
        "tool_call_id": new_ulid(),
        "parent_span_id": parent_span_id,
        "started_at": started_at,
        "finished_at": finished_at,
        "duration_ms": duration_ms,
        "tool_name": name,
        "tool_version": "unknown",
        "tool_provider": f"mcp://{server.name}",
        "transport": "mcp",
        "mutates": False,
        "mutation_class": "unknown",
        "arguments": arguments,
        "arguments_schema_ref": None,
        "result": None,
        "result_schema_ref": None,
        "status": "error" if is_error else "success",
        "agent_call_id": None,
        "mcp": {
            "server_name": server.name,
            "server_version": server.version,
            "method": method,
            "request_id": str(request_envelope.get("id", "")),
            "envelope": omit_typed_values(request_envelope),
            "response_envelope": response_envelope,
        },
        "extensions": {
            "io.novafabric.capture_method": "proxy",
            "io.novafabric.mcp_protocol_version": server.protocol_version,
            MCP_TOOL_DEFINITION_EXT: definition,
            "io.novafabric.transport_kind": "http",
        },
    }
    if streamed:
        record["extensions"]["io.novafabric.streaming"] = {
            "streamed": True,
            "chunk_count": chunk_count,
        }
    if is_error:
        record["error"] = _jsonrpc_error(response_envelope.get("error"))
    else:
        result = response_envelope.get("result")
        if isinstance(result, dict):
            record["result"] = result
            _mark_tool_error(record, result)
    return record


def _called_tool(request_msg: dict[str, Any]) -> Any:
    """The tool a ``tools/call`` names, of whatever type the client sent."""
    params = request_msg.get("params")
    return params.get("name") if isinstance(params, dict) else None


def _ask_offers(offers: ToolOffers, request_msg: Any) -> int:
    """The ticket of one POST about to be forwarded; each tool it calls is digested
    while the upstream answers."""
    messages = _messages(request_msg)
    listings = [m for m in messages if _is_tools_list(m)]
    ticket = (
        offers.ask(first=any(_is_first_page(m) for m in listings))
        if listings else offers.ticket()
    )
    for message in messages:
        if _is_tools_call(message):
            offers.prepare(_called_tool(message), before=ticket)
    return ticket


def _settle_offers(offers: ToolOffers, request_msg: Any, ticket: int) -> None:
    """Wait, briefly and outside any lock, for the digests the record of a POST names."""
    called = [_called_tool(m) for m in _messages(request_msg) if _is_tools_call(m)]
    offers.settle(called, before=ticket)


def _offered(offers: ToolOffers, ticket: int | None, request_msg: dict[str, Any]) -> str:
    """The digest in *offers* of the tool a ``tools/call`` names, else ``unknown``.

    Does not wait: the caller may hold the lock every client's record takes.
    """
    if ticket is None:
        return UNKNOWN_DEFINITION
    return offers.digest(_called_tool(request_msg), before=ticket, wait_s=0.0)


def _aggregate_sse_for_response(body: bytes, request_id: Any) -> dict[str, Any]:
    """The JSON-RPC response to *request_id* (see :func:`_is_response_to`) in an SSE
    byte stream, else an empty dict.

    SSE events are separated by blank lines, each with ``data:``-prefixed lines.
    The MCP HTTP+SSE transport sends each JSON-RPC message as one event; progress
    notifications carry no ``id``, only the final response carries the request's.
    """
    answer = Answer("text/event-stream", [str(request_id)])
    answer.feed(body)
    return answer.response(request_id)[0]


def _is_response_to(msg: Any, request_id: Any) -> TypeGuard[dict[str, Any]]:
    """True for the JSON-RPC response to *request_id*: a message with that id and a
    ``result`` or ``error``, and no ``method``. A request the server sends the client
    (``elicitation/create``, ``sampling/createMessage``) numbers its ids on its own,
    so it can carry the same id and is not the response; a notification has no id at
    all. Ids compare as strings, so a server answering ``"42"`` to ``42`` still
    matches (deliberately lenient, as before)."""
    return (
        isinstance(msg, dict)
        and "method" not in msg
        and ("result" in msg or "error" in msg)
        and "id" in msg
        and str(msg["id"]) == str(request_id)
    )


def _response_in(parsed: Any, request_id: Any, *, batched: bool) -> dict[str, Any]:
    """The response to *request_id* in a JSON answer body, else an empty dict.

    A lone request takes a lone object whatever its id. In a batch each call takes
    the entry with its id, or the one error with a null id that refuses the batch.
    """
    if isinstance(parsed, dict) and (
        not batched or (parsed.get("id") is None and "error" in parsed)
    ):
        return parsed
    return next((m for m in _messages(parsed) if _is_response_to(m, request_id)), {})


def _count_sse_events(body: bytes) -> int:
    """Count the number of SSE events in a body (one event per
    blank-line-terminated block containing at least one ``data:`` line)."""
    answer = Answer("text/event-stream", [])
    answer.feed(body)
    return answer.events


def _answer_for(request_msg: Any, content_type: str) -> Answer:
    """The :class:`Answer` that keeps the responses *request_msg* is recorded from."""
    return Answer(content_type, [
        str(m.get("id")) for m in _messages(request_msg) if _is_read(m)
    ])


@dataclass
class _Flight:
    """A request the HTTP proxy has forwarded and not yet recorded."""

    request_msg: Any
    started_at: str
    t0: float
    content_type: str = "application/json"
    answer: Answer | None = None
    ticket: int = 0
    #: Held while a piece goes to the client and into ``answer``, so that a stop does
    #: not record the request in between, as unanswered, when the client has the answer.
    _passing: threading.Lock = field(default_factory=threading.Lock)
    _closed: bool = False

    def pass_on(self, piece: bytes, *, sink: ResponseSink | None, read: bool = True) -> bool:
        """Send *piece* to *sink* and read it for the record. False once the request is
        closed: then neither, as the client must not get what the record cannot say."""
        with self._passing:
            if self._closed:
                return False
            if sink is not None:
                sink.write(piece)
            if read and self.answer is not None:
                self.answer.feed(piece)
            return True

    def close(self, timeout_s: float) -> None:
        """Pass nothing on from here. Waits up to *timeout_s* for a piece under way: a
        client that takes no bytes must not hold up the stop."""
        got = self._passing.acquire(timeout=timeout_s)
        self._closed = True
        if got:
            self._passing.release()


#: Request headers the MCP proxy sets itself (not copied from the client).
_MCP_PROXY_SET_HEADERS = frozenset({"content-type", "accept", "accept-encoding", "content-length"})


#: Default limit on each upstream read of the HTTP proxy. A tool can work for a long
#: time without sending a byte, so this is far above the usual request timeout.
DEFAULT_UPSTREAM_TIMEOUT_S = 3600.0
#: Longest wait for a client, or the upstream, to take bytes; not raised with the
#: read limit.
_WRITE_TIMEOUT_S = 60.0
#: Read limit for a message that expects no reply (a notification): no tool is at
#: work on it, and its client is not watched.
_NO_REPLY_TIMEOUT_S = 60.0


def _media_type(response: "httpx.Response") -> str:
    return str(response.headers.get("content-type", "application/json")).split(";")[0].strip()


class MCPHttpProxy:
    """Transparent MCP HTTP proxy.

    Listens on a TCP port; forwards POST requests to an upstream HTTP MCP
    server and streams responses (JSON or SSE) back to the client. Every
    ``tools/call`` request that receives a matching response is recorded
    as one ``tool-calls.jsonl`` entry, with SSE-aggregated content
    flagged via ``extensions.io.novafabric.streaming``.
    """

    def __init__(
        self,
        *,
        listen_host: str,
        listen_port: int,
        upstream_url: str,
        writer: "CapsuleWriter",
        parent_span_id: str,
        upstream_timeout_s: float = DEFAULT_UPSTREAM_TIMEOUT_S,
        allowed_hosts: frozenset[str] = frozenset(),
    ) -> None:
        if (problem := upstream_url_error(upstream_url)) is not None:
            raise ValueError(f"upstream_url {problem}")
        self._listen_host = listen_host
        self._listen_port = listen_port
        self._upstream_url = upstream_url
        self._writer = writer
        self._parent_span_id = parent_span_id
        self._upstream_timeout_s = upstream_timeout_s
        self._allowed_hosts = allowed_hosts
        self._state = _ProxyState()
        self._server: Any = None  # set in run()
        #: Requests awaiting their record; whoever removes one records it, under the lock.
        self._flights: dict[int, _Flight] = {}
        self._flight_lock = threading.Lock()
        self._stopped = False
        self._hangups = HangupWatch()

    def _timeout(self, *, expects_reply: bool = True) -> "httpx.Timeout":
        import httpx

        read = self._upstream_timeout_s
        return httpx.Timeout(
            read if expects_reply else min(read, _NO_REPLY_TIMEOUT_S),
            connect=min(self._upstream_timeout_s, _CONNECT_TIMEOUT_S),
            write=min(self._upstream_timeout_s, _WRITE_TIMEOUT_S),
        )

    def serve_one_request_for_test(self, request_body: bytes) -> tuple[int, bytes, str | None]:
        """Test seam: process a single client POST as if received over HTTP,
        without binding a real socket. Returns (status_code, body, content_type).

        The actual HTTP server uses the same internal logic
        (:meth:`_handle_request_bytes`) so this function and the
        BaseHTTPRequestHandler path behave identically.
        """
        return self._handle_request_bytes(request_body)

    def _handle_request_bytes(
        self, request_body: bytes, request_headers: dict[str, str] | None = None
    ) -> tuple[int, bytes, str | None]:
        """Forward ``request_body`` upstream, return (status, body, content-type)."""
        status, body, content_type, _headers = self._handle_request_ex(
            request_body, request_headers
        )
        return status, body, content_type

    def _handle_request_ex(
        self, request_body: bytes, request_headers: dict[str, str] | None = None
    ) -> tuple[int, bytes, str | None, list[tuple[str, str]]]:
        """:meth:`_handle_request_bytes` plus the upstream response headers to relay.

        Records the tools/call into ``tool-calls.jsonl`` if the request's
        method is ``tools/call`` and a matching response is received.

        The client's request headers go upstream (minus hop-by-hop ones and the three the
        proxy sets itself) and the upstream's response headers come back. Under MCP's
        Streamable HTTP transport the server returns ``Mcp-Session-Id`` on ``initialize`` and
        the client must echo it; the proxy dropped it both ways, so a session-requiring
        server answered 400 to every later request, and ``Authorization`` was stripped too
        (review capture-runners-13).
        """
        import httpx

        upstream_headers = self._upstream_headers(request_headers)
        request_msg = _parse_http_request(request_body)
        ticket = _ask_offers(self._state.offers, request_msg)

        started_at = _now()
        t0 = time.monotonic()
        try:
            response = httpx.post(
                self._upstream_url,
                content=request_body,
                headers=upstream_headers,
                timeout=self._timeout(),
            )
        except httpx.HTTPError as exc:
            # Upstream unreachable. Synthesize a JSON-RPC error response so
            # the client gets something structured back.
            error_body = self._unreachable(request_msg,
                                           f"upstream unreachable: {failure_text(exc)}",
                                           started_at, t0, ticket=ticket)
            return 502, error_body, "application/json", []

        duration_ms = int((time.monotonic() - t0) * 1000)
        relay_headers = _filter_response_headers(response.headers)
        ct_header = response.headers.get("content-type", "application/json")
        content_type = ct_header.split(";")[0].strip()
        body_bytes = response.content
        _settle_offers(self._state.offers, request_msg, ticket)
        self._after_response(
            request_msg, content_type, body_bytes, started_at, duration_ms, ticket=ticket
        )
        return response.status_code, body_bytes, content_type, relay_headers

    def _relay(
        self, request_body: bytes, request_headers: dict[str, str] | None, sink: ResponseSink,
        *, client: socket.socket | None = None,
    ) -> None:
        """Forward one POST, relaying an SSE answer to the client as it arrives.

        A JSON answer is read whole and sent with its length, as
        :meth:`_handle_request_ex` does; one over the recording cap is relayed as it
        arrives instead. A ``tools/call`` is recorded once the
        stream ends, from what reached the client, before the client is told the
        stream is complete; a failure to record never cuts the client's stream.
        A hang-up on *client* during an SSE answer ends the upstream request,
        however silent the stream is; nothing is ended before its headers arrive.
        If the matching JSON-RPC response arrived, the record is that response
        however the stream ended. If it did not, the record is an error: the
        upstream failed (``UpstreamError``) or the client hung up
        (``ClientDisconnected``); ``mcp.response_envelope`` stays empty.
        """
        import httpx

        request_msg = _parse_http_request(request_body)
        # Keep the bytes only for an answer the proxy reads: a long stream of
        # anything else is relayed without being held.
        keep = any(_is_read(m) for m in _messages(request_msg))
        started_at = _now()
        t0 = time.monotonic()
        ticket = _ask_offers(self._state.offers, request_msg)
        # A listing leaves no record, so its answer goes out before it is read.
        read_later = keep and all(
            _is_tools_list(m) for m in _messages(request_msg) if _is_read(m)
        )
        flight = _Flight(request_msg, started_at, t0, ticket=ticket)
        if keep:
            with self._flight_lock:
                if not self._stopped:
                    self._flights[id(flight)] = flight
            if id(flight) not in self._flights:
                # Forwarded now, its outcome could no longer be recorded.
                sink.start(503, None, [], 0)
                return
        answer: Answer | None = None
        whole = b""
        status = 502
        content_type = "application/json"
        relay_headers: list[tuple[str, str]] = []
        streaming = False
        client_gone = False
        closed = False  # the proxy was stopped, and has recorded this request
        failure: Exception | None = None
        abort = UpstreamAbort()
        expects_reply = any("method" in m and "id" in m for m in _messages(request_msg))
        try:
            with (
                httpx.Client(timeout=self._timeout(expects_reply=expects_reply)) as upstream,
                upstream.stream(
                    "POST", self._upstream_url, content=request_body,
                    headers=self._upstream_headers(request_headers),
                ) as response,
                self._hangups.watching(
                    client if expects_reply and _media_type(response) == "text/event-stream"
                    else None,
                    abort, response,
                ),
            ):
                status = response.status_code
                content_type = _media_type(response)
                relay_headers = _filter_response_headers(response.headers)
                if keep:
                    answer = _answer_for(request_msg, content_type)
                    flight.content_type, flight.answer = content_type, answer
                pieces = response.iter_bytes()
                held: list[bytes] = []
                length: int | None = None
                if content_type != "text/event-stream":
                    size = 0
                    for piece in pieces:
                        held.append(piece)
                        size += len(piece)
                        if not flight.pass_on(piece, sink=None):
                            closed = True
                            break
                        if size > _bounded.MAX_RECORDED_MESSAGE_BYTES:
                            streaming = True  # too large to hold: relay it from here
                            declared = response.headers.get("content-length", "")
                            if declared.isdigit() and not response.headers.get(
                                "content-encoding"
                            ):
                                length = int(declared)
                            break
                    else:
                        whole = b"".join(held)
                else:
                    streaming = True
                if streaming:
                    try:
                        sink.start(status, content_type, relay_headers, length)
                        # The held pieces have been read for the record already.
                        closed = not (
                            all(flight.pass_on(p, sink=sink, read=False) for p in held)
                            and all(flight.pass_on(p, sink=sink) for p in pieces)
                        )
                    except OSError:
                        # The client hung up (or took no bytes for the write
                        # timeout): leaving the block closes the upstream stream.
                        client_gone = True
        except httpx.HTTPError as exc:
            failure = exc
        except Exception as exc:  # noqa: BLE001 - recorded and logged, never silent
            failure = exc
            if not abort.aborted:
                _log.warning("mcp-proxy: relay to %s failed: %s: %s",
                             redacted_url(self._upstream_url), type(exc).__name__,
                             failure_text(exc))
        if closed:
            # Cut short, like the connection when the process ends: never marked complete.
            if not streaming:
                sink.start(503, None, [], 0)
            return
        if abort.aborted:
            # Whatever ending the request made the upstream read raise is not its failure.
            client_gone, failure = True, None
        failed_with = failure_text(failure) if failure is not None else None

        if failure is not None and not streaming:
            prefix = (
                "upstream unreachable" if isinstance(failure, httpx.HTTPError)
                else "upstream request failed"
            )
            with self._flight_lock:
                mine = not keep or self._flights.pop(id(flight), None) is not None
                error_body = self._unreachable(
                    request_msg, f"{prefix}: {failed_with}", started_at, t0,
                    record=mine, ticket=ticket,
                )
            sink.start(502, "application/json", [], len(error_body))
            sink.write(error_body)
            return

        duration_ms = int((time.monotonic() - t0) * 1000)
        # Why a streamed tools/call has no response, if it has none: applied only
        # when the matching response did not arrive.
        no_response: tuple[str, str, str] | None = None
        if streaming and isinstance(failure, httpx.TimeoutException):
            no_response = ("timeout", "UpstreamTimeout",
                           f"no bytes from the upstream for {self._upstream_timeout_s:g} s")
        elif streaming and failed_with is not None:
            no_response = ("error", "UpstreamError", failed_with)
        elif client_gone:
            no_response = ("error", "ClientDisconnected",
                           "the client closed the connection mid-stream")
        elif streaming:
            no_response = ("error", "NoResponse",
                           "the stream ended without the response to this request")
        elif status >= 400:
            no_response = ("error", "HttpError", f"HTTP {status} without a JSON-RPC response")
        if read_later:
            with self._flight_lock:
                self._flights.pop(id(flight), None)
            self._state.offers.arrived(ticket)
            try:
                if not streaming:
                    sink.start(status, content_type, relay_headers, len(whole))
                    sink.write(whole)
                elif failure is None and not client_gone:
                    sink.end()
            finally:
                self._after_response(
                    request_msg, content_type, b"" if answer is None else answer,
                    started_at, duration_ms, no_response=no_response, ticket=ticket,
                )
            return
        _settle_offers(self._state.offers, request_msg, ticket)
        with self._flight_lock:
            if not keep or self._flights.pop(id(flight), None) is not None:
                try:
                    self._after_response(
                        request_msg, content_type, b"" if answer is None else answer,
                        started_at, duration_ms, no_response=no_response, ticket=ticket,
                    )
                except Exception as exc:  # noqa: BLE001 - the client's response comes first
                    _log.warning("mcp-proxy: could not record a call: %r", exc)
        if not streaming:
            sink.start(status, content_type, relay_headers, len(whole))
            sink.write(whole)
        elif failure is None and not client_gone:
            sink.end()

    def _upstream_headers(self, request_headers: dict[str, str] | None) -> dict[str, str]:
        headers = {
            k: v for k, v in _filter_forwarded_headers(request_headers or {}).items()
            if k.lower() not in _MCP_PROXY_SET_HEADERS
        }
        headers.update({
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        })
        return headers

    def _record_in_flight(self) -> None:
        """Record every request still open when the proxy is stopped: from the answer
        as far as it got, else as ``NoResponse``. Nothing is forwarded after this, in
        either direction, so a client never has an answer that its record lacks."""
        deadline = time.monotonic() + _STOP_DRAIN_SECONDS
        with self._flight_lock:
            self._stopped = True
            flights = list(self._flights.values())
            self._flights.clear()
            for flight in flights:
                flight.close(max(0.0, deadline - time.monotonic()))
                self._after_response(
                    flight.request_msg, flight.content_type,
                    b"" if flight.answer is None else flight.answer,
                    flight.started_at, int((time.monotonic() - flight.t0) * 1000),
                    no_response=("error", "NoResponse",
                                 "the proxy was stopped before the response to this request"),
                    ticket=flight.ticket,
                )

    def _unreachable(
        self, request_msg: Any, message: str, started_at: str, t0: float,
        *, record: bool = True, ticket: int | None = None,
    ) -> bytes:
        """The JSON-RPC error the client gets when the upstream gave no answer (one
        per request of a batch); each ``tools/call`` is recorded with its own."""
        requests = [m for m in _messages(request_msg) if "method" in m and "id" in m]
        errors = [
            {"jsonrpc": "2.0", "id": m.get("id"), "error": {"code": -32000, "message": message}}
            for m in requests
        ]
        for request, error in zip(requests, errors):
            if record and _is_tools_call(request):
                self._record_tools_call(
                    request_msg=request,
                    response_msg=error,
                    started_at=started_at,
                    duration_ms=int((time.monotonic() - t0) * 1000),
                    streamed=False,
                    chunk_count=0,
                    ticket=ticket,
                )
        if isinstance(request_msg, list) and errors:
            return json.dumps(errors).encode()
        return json.dumps(errors[0] if errors else {
            "jsonrpc": "2.0",
            "id": request_msg.get("id") if isinstance(request_msg, dict) else None,
            "error": {"code": -32000, "message": message},
        }).encode()

    def _after_response(
        self,
        request_msg: Any,
        content_type: str,
        body: bytes | Answer,
        started_at: str,
        duration_ms: int,
        *,
        no_response: tuple[str, str, str] | None = None,
        ticket: int | None = None,
    ) -> None:
        """Note what an ``initialize`` or ``tools/list`` answer says and record each
        ``tools/call``, from the answer body as the client received it. *ticket*
        is the request's place among them (``ToolOffers``)."""
        batched = isinstance(request_msg, list)
        if isinstance(body, bytes):
            answer = _answer_for(request_msg, content_type)
            answer.feed(body)
        else:
            answer = body
        for message in _messages(request_msg):
            try:
                self._after_one(
                    message, content_type, answer, started_at, duration_ms,
                    batched=batched, no_response=no_response, ticket=ticket,
                )
            except Exception as exc:  # noqa: BLE001 - one call never costs the others
                note_capture_failure("mcp-proxy", "tool-calls", exc)

    def _after_one(
        self,
        request_msg: dict[str, Any],
        content_type: str,
        answer: Answer,
        started_at: str,
        duration_ms: int,
        *,
        batched: bool,
        no_response: tuple[str, str, str] | None,
        ticket: int | None,
    ) -> None:
        # Capture the initialize response's serverInfo so subsequent
        # tools/call records carry the right server identity.
        if _is_initialize(request_msg):
            if content_type == "text/event-stream":
                resp: Any = answer.response(request_msg.get("id"))[0]
            else:
                resp = answer.body()[0] if content_type == "application/json" else {}
            if isinstance(resp, dict) and isinstance(resp.get("result"), dict):
                self._capture_initialize(resp["result"])

        if not (_is_tools_call(request_msg) or _is_tools_list(request_msg)):
            return

        # Build the response envelope to record.
        if content_type == "text/event-stream":
            response_msg, truncated = answer.response(request_msg.get("id"))
            chunk_count = answer.events
            streamed = True
        else:
            parsed, truncated = answer.body()
            response_msg = _response_in(parsed, request_msg.get("id"), batched=batched)
            chunk_count = 0
            streamed = False
        _note_identity(self._state, response_msg.get("result"))
        if _is_tools_list(request_msg):
            if ticket is not None:
                _note_offer(
                    self._state, ticket, response_msg.get("result"), truncated=truncated
                )
            return

        # An HTTP error body such as ``{"detail": "Unauthorized"}`` is not a
        # JSON-RPC response, so the call did not succeed.
        if "result" in response_msg or "error" in response_msg:
            no_response = None
        elif no_response is None:
            no_response = ("error", "NoResponse", "the answer held no JSON-RPC response")

        self._record_tools_call(
            request_msg=request_msg,
            response_msg=response_msg,
            started_at=started_at,
            duration_ms=duration_ms,
            streamed=streamed,
            chunk_count=chunk_count,
            no_response=no_response,
            truncated=truncated and bool(response_msg),
            ticket=ticket,
        )

    def _record_tools_call(
        self,
        *,
        request_msg: dict[str, Any],
        response_msg: dict[str, Any],
        started_at: str,
        duration_ms: int,
        streamed: bool,
        chunk_count: int,
        no_response: tuple[str, str, str] | None = None,
        truncated: bool = False,
        ticket: int | None = None,
    ) -> None:
        """Record one ``tools/call``. ``no_response`` is ``(status, error type,
        message)`` when no JSON-RPC response to it arrived."""
        server = _record_identity(self._state, response_msg.get("result"))
        # Before the call's own record, as the stdio pumps order them. A truncated
        # answer holds only its naming fields, which give no legs.
        _capture_legs(
            self._state, self._writer,
            (request_msg, "client_to_server"), (response_msg, "server_to_client"),
        )
        record = _record_from_http_call(
            request_envelope=request_msg,
            response_envelope=response_msg,
            started_at=started_at,
            finished_at=_now(),
            duration_ms=duration_ms,
            parent_span_id=self._parent_span_id,
            server=server,
            streamed=streamed,
            chunk_count=chunk_count,
            definition=_offered(self._state.offers, ticket, request_msg),
        )
        _mark_truncated(record, request=False, response=truncated)
        if no_response is not None:
            record["status"] = no_response[0]
            record["error"] = {
                "type": no_response[1], "message": no_response[2], "traceback_ref": None,
            }
        try:
            self._writer.append_tool_call(record)
        except Exception as exc:  # noqa: BLE001 - bookkeeping never breaks the proxy
            note_capture_failure("mcp-proxy", "tool-calls", exc)

    def _capture_initialize(self, result: dict[str, Any]) -> None:
        _note_identity(self._state, result)
        with self._state.lock:
            proto = identity_text(result.get("protocolVersion"))
            if proto is not None:
                self._state.server.protocol_version = proto

    def run(self) -> int:
        """Start the HTTP server and serve until shutdown signal.

        Returns the exit code: 0 on a clean shutdown, ``128 + signal`` after
        SIGINT, SIGTERM or SIGHUP, which first records the calls still open.
        Blocks the calling thread.
        """
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        proxy_self = self

        class _Handler(QuietHangUp, BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 — stdlib API
                refusal = browser_refusal(
                    self.headers, proxy_self._listen_host, proxy_self._allowed_hosts
                )
                if refusal is not None:
                    _log.warning("mcp-proxy: refused a request: %s", refusal)
                    self.send_error(403, refusal)
                    return
                body = read_request_body(self)
                if body is None:
                    return
                hdrs = {str(k): str(v) for k, v in self.headers.items()}
                proxy_self._relay(
                    body, hdrs,
                    HandlerSink(self, write_timeout_s=min(
                        proxy_self._upstream_timeout_s, _WRITE_TIMEOUT_S
                    )),
                    client=self.connection,
                )

            def log_message(self, fmt: str, *args: Any) -> None:  # noqa: N802
                # Silence stdlib's per-request stderr logging; the proxy is
                # a transport, not a web server.
                return

        with ThreadingHTTPServer((self._listen_host, self._listen_port), _Handler) as srv:
            self._server = srv
            with _StopSignals() as signals:
                code = signals.serve(srv)
                if signals.received:
                    self._record_in_flight()
        return code
