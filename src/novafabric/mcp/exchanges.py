"""SEP-2322 multi-round-trip exchange capture (NF-038 R3–R5, R10).

MCP 2026-07-28 replaced server-initiated sampling/elicitation with
**payload-carried multi-round-trip** exchanges (Multi Round-Trip Requests): the
server answers ``tools/call``, ``prompts/get`` or ``resources/read`` with a result
whose ``resultType`` is ``input_required`` and an ``inputRequests`` map, and the
client retries the request with a matching ``inputResponses`` map, possibly several
times. Capturing those as opaque blobs would lose the ordering and round structure
a replay needs (spec §5 rejects exactly that), so each entry of either map becomes
a first-class, round-indexed record. The record holds a digest; the content stays
in the messages' own records, except what a person typed, which is not stored at
all (:func:`omit_typed_values`).

Functions over already-parsed JSON-RPC messages, with no proxy state beyond the
tracker you hand it, so the wire behaviour can be tested without a live MCP
server. The one piece of I/O is reading the content-digest key (creating it on
first use) to digest a typed response.

Two invariants the tests pin:

- **Grouping is never by arrival order.** Concurrent exchanges interleave on the
  wire; keying off order would splice two conversations together, which is worse
  than not capturing them. A retry has a new JSON-RPC id, so it is matched to the
  answer it follows by the echoed ``requestState`` and the request itself (method
  and parameters). When more than one open exchange matches, none is chosen.
- **``round`` counts request/response *pairs*, not messages.** A two-round
  exchange yields four records with rounds 1,1,2,2 (AC2), so a reader can see
  the turn structure rather than a flat message list.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, Final

from novafabric.capture._ulid import new_ulid
from novafabric.capture.content_digest import (
    cached_digest_key,
    digest_key_id,
    keyed_digest,
)
from novafabric.capture.secrets import redact_identifiers, redact_json_strings

#: Newest MCP revision this build understands (spec §1).
SUPPORTED_PROTOCOL_VERSION: Final[str] = "2026-07-28"

#: Prior shipped revision. R2 requires selecting behaviour per the negotiated
#: version rather than assuming the newest.
LEGACY_PROTOCOL_VERSION: Final[str] = "2025-06-18"

#: Draft SEP-2322 method names. The published 2026-07-28 revision defines neither;
#: they stay recognised so a peer that does send them is still recorded.
INPUT_REQUIRED: Final[str] = "elicitation/inputRequired"
INPUT_RESPONSES: Final[str] = "elicitation/inputResponses"

#: ``resultType`` of an answer that asks for input (2026-07-28).
INPUT_REQUIRED_RESULT_TYPE: Final[str] = "input_required"

#: The requests a server may answer that way.
MRTR_METHODS: Final[frozenset[str]] = frozenset(
    {"tools/call", "prompts/get", "resources/read"}
)

#: What an ``inputRequests`` entry may ask for.
INPUT_METHODS: Final[frozenset[str]] = frozenset(
    {"elicitation/create", "sampling/createMessage", "roots/list"}
)

#: Which entry of ``inputRequests`` / ``inputResponses`` a record is.
INPUT_KEY_EXT: Final[str] = "io.novafabric.mcp_input_key"

#: Written in place of what a person typed: the marker withheld content has elsewhere
#: (``capture._content_projection.WITHHELD_TEXT``).
WITHHELD_TEXT: Final[str] = "(withheld)"

#: The ``action`` of an elicitation response; anything else there is withheld.
_ACTIONS: Final[frozenset[str]] = frozenset({"accept", "decline", "cancel"})

#: Responses the client produces itself, so nobody typed them.
_MACHINE_METHODS: Final[frozenset[str]] = frozenset(
    {"sampling/createMessage", "roots/list"}
)

#: Id of the key behind a ``hmac-sha256:`` ``payload_digest``.
DIGEST_KEY_ID_EXT: Final[str] = "io.novafabric.mcp_digest_key_id"
_TYPED_DIGEST_DOMAIN: Final[str] = "mcp.input_response.v1"

_log = logging.getLogger(__name__)

#: Requests awaiting an answer, and answers awaiting a retry, kept per tracker.
_MAX_OPEN: Final[int] = 1000
_MAX_KEY_CHARS: Final[int] = 200

#: Namespaced key carrying a detected Tasks extension (R5). Reverse-DNS so it
#: cannot collide with a future first-class field.
TASKS_EXTENSION_KEY: Final[str] = "io.modelcontextprotocol.tasks"


def _canonical(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"))


def payload_digest(payload: Any) -> str:
    """Stable ``sha256:`` digest over a JSON payload.

    Canonical (sorted keys, no whitespace) so the same logical payload digests
    identically regardless of wire formatting — otherwise a digest would
    compare unequal for a purely cosmetic difference.
    """
    return "sha256:" + hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()


def _typed_digest_fields(payload: Any) -> tuple[dict[str, str], dict[str, Any]]:
    """``(record fields, extensions)`` digesting a response a person typed.

    A plain hash of a short value (a password, a PIN) can be guessed by hashing
    candidates, so the digest is keyed with the installation's content-digest key.
    With no usable key there is no digest, never an unkeyed one.
    """
    try:
        key = cached_digest_key()
        digest = keyed_digest(key, _canonical(payload), domain=_TYPED_DIGEST_DOMAIN)
        key_id = digest_key_id(key)
    except Exception as exc:  # noqa: BLE001 -- the record is still written
        _log.warning(
            "capture: no digest for a typed MCP input response (%s)",
            type(exc).__name__,
            extra={"nova_event": "capture.mcp_typed_digest_unavailable",
                   "error_type": type(exc).__name__},
        )
        return {}, {}
    return {"payload_digest": "hmac-sha256:" + digest}, {DIGEST_KEY_ID_EXT: key_id}


def detect_tasks_extension(message: dict[str, Any]) -> dict[str, Any] | None:
    """Record a Tasks extension's *presence and digest* without understanding it.

    Tasks moved from core to an optional extension in 2026-07-28. NovaFabric
    deliberately does not implement its semantics (spec §2 non-goal) — but a
    capsule that silently dropped it would lose provenance. So we record that
    it was there and what it hashed to, which is forward-compatible with an
    extension we have never seen.
    """
    for container in (message, message.get("params") or {}):
        if not isinstance(container, dict):
            continue
        extensions = container.get("extensions")
        if isinstance(extensions, dict) and TASKS_EXTENSION_KEY in extensions:
            return {
                "present": True,
                # Redacted first, as the leg's own payload digest is: a
                # detected secret must leave no digest to test guesses against.
                "digest": payload_digest(
                    redact_json_strings(extensions[TASKS_EXTENSION_KEY])
                ),
            }
    return None


def protocol_version_note(negotiated: str | None) -> str | None:
    """Warn about a version newer than we know, without refusing it (R10).

    Best-effort passthrough is deliberate: a proxy that refused an unknown
    version would break a working client to protect a capture guarantee that
    is secondary to the user's workload.
    """
    if not negotiated or negotiated in (SUPPORTED_PROTOCOL_VERSION, LEGACY_PROTOCOL_VERSION):
        return None
    if negotiated > SUPPORTED_PROTOCOL_VERSION:
        return (
            f"MCP protocol {negotiated} is newer than the newest this build "
            f"understands ({SUPPORTED_PROTOCOL_VERSION}); messages are passed "
            f"through unchanged and captured best-effort."
        )
    return (
        f"MCP protocol {negotiated} is older than the versions this build "
        f"targets; capture proceeds best-effort."
    )


def is_exchange_leg(record: dict[str, Any]) -> bool:
    """True for an exchange record in ``tool-calls.jsonl``: it is not a tool call."""
    return (
        record.get("kind") == "mcp"
        and "mcp_exchange_id" in record
        and "tool_name" not in record
    )


def count_tool_call_lines(lines: Iterable[str]) -> int:
    """Records in ``tool-calls.jsonl`` that are tool calls, not exchange legs.

    A line that cannot be read still counts: it may have been one.
    """
    count = 0
    for line in lines:
        if not line.strip():
            continue
        if '"mcp_exchange_id"' in line:
            try:
                record = json.loads(line)
            except (ValueError, RecursionError):
                record = None
            if isinstance(record, dict) and is_exchange_leg(record):
                continue
        count += 1
    return count


def _id_key(rpc_id: Any) -> str:
    """A JSON-RPC id with its type kept: ``1`` and ``"1"`` differ."""
    return json.dumps(rpc_id, sort_keys=True)


def _call_digest(method: str, params: dict[str, Any]) -> str:
    """What stays the same between a request and its retry. Memory only, never stored."""
    same = {
        k: v for k, v in params.items()
        if k not in ("inputResponses", "requestState", "_meta")
    }
    return payload_digest({"method": method, "params": same})


def _response_method(response: Any) -> str | None:
    """What *response* answers, from its own fields, when its request is not known."""
    if not isinstance(response, dict):
        return None
    if "action" in response:
        return "elicitation/create"
    if "model" in response and "role" in response:
        return "sampling/createMessage"
    if "roots" in response:
        return "roots/list"
    return None


def _without_typed_values(response: Any) -> Any:
    """One ``inputResponses`` entry as it may be stored.

    Unless it is a sampling or roots answer it may hold what a person typed, so only
    a valid ``action`` is kept: each other field is marked, an unknown shape included.
    """
    if _response_method(response) in _MACHINE_METHODS:
        return response
    if not isinstance(response, dict):
        return WITHHELD_TEXT
    return {
        name: value
        if name == "action" and isinstance(value, str) and value in _ACTIONS
        else WITHHELD_TEXT
        for name, value in response.items()
    }


def omit_typed_values(message: dict[str, Any]) -> dict[str, Any]:
    """*message* as it may be stored: a copy without what a person typed into its
    ``inputResponses``, or *message* itself when it has none. The input keys stay."""
    params = message.get("params")
    if not isinstance(params, dict) or params.get("inputResponses") is None:
        return message
    responses = params["inputResponses"]
    kept = (
        {key: _without_typed_values(value) for key, value in responses.items()}
        if isinstance(responses, dict) else WITHHELD_TEXT
    )
    return {**message, "params": {**params, "inputResponses": kept}}


def carries_typed_values(message: dict[str, Any]) -> bool:
    """Whether :func:`omit_typed_values` leaves out something a person typed."""
    return omit_typed_values(message) != message


def omit_error_text(response: dict[str, Any]) -> dict[str, Any]:
    """*response* as it may be stored when the request carried typed values: an error
    can quote what was sent, in forms no search would find, so only an integer
    ``code`` of it is kept. A ``result`` is unchanged."""
    if "error" not in response:
        return response
    error = response["error"]
    kept = (
        {
            name: value if name == "code" and isinstance(value, int) else WITHHELD_TEXT
            for name, value in error.items() if name in ("code", "message", "data")
        }
        if isinstance(error, dict) else WITHHELD_TEXT
    )
    return {**response, "error": kept}


@dataclass
class _Exchange:
    exchange_id: str
    round: int = 1
    #: True once the request leg has been seen and we await its response.
    awaiting_response: bool = False


def _leg_record(
    message: dict[str, Any],
    method: str,
    exchange: _Exchange,
    direction: str,
    payload: Any,
    protocol_version: str | None,
    *,
    typed: bool,
) -> dict[str, Any]:
    # Over the redacted payload, so a detected secret leaves no digest to test
    # guesses against (as ADR-0306 does for `record.tool`).
    redacted = redact_json_strings(payload)
    digest, extensions = (
        _typed_digest_fields(redacted)
        if typed else ({"payload_digest": payload_digest(redacted)}, {})
    )
    record: dict[str, Any] = {
        "tool_call_id": new_ulid(),
        "kind": "mcp",
        "mcp_method": method,
        "mcp_exchange_id": exchange.exchange_id,
        "round": exchange.round,
        "direction": direction,
        **digest,
        # An elicitation exchange asks a human for input; it does not act
        # on the world. Marking it mutating would inflate the
        # mutating-tool count the replay-safety gate reads.
        "mutates": False,
    }
    if protocol_version:
        record["mcp_protocol_version"] = protocol_version

    tasks = detect_tasks_extension(message)
    if tasks is not None:
        extensions = {TASKS_EXTENSION_KEY: tasks, **extensions}
    if extensions:
        record["extensions"] = extensions
    return record


@dataclass
class _Open:
    """An ``input_required`` answer whose retry has not been seen."""

    call: str
    request_state: Any
    exchange: _Exchange
    #: ``inputRequests`` key to the method it asked for.
    asked: dict[str, str]


@dataclass
class ExchangeTracker:
    """Groups exchange legs into rounds.

    One tracker per proxied session. Not thread-safe by itself — the proxy
    holds its own lock, and duplicating locking here would be a second place
    for it to be wrong.
    """

    _by_rpc_id: dict[str, _Exchange] = field(default_factory=dict)
    #: Request id to (call digest, the exchange it retries).
    _requests: dict[str, tuple[str, _Exchange | None]] = field(default_factory=dict)
    _open: list[_Open] = field(default_factory=list)

    def observe_all(
        self,
        message: dict[str, Any],
        *,
        direction: str,
        protocol_version: str | None = None,
    ) -> list[dict[str, Any]]:
        """The capture records *message* gives rise to, often none.

        One per ``inputRequests`` entry of an ``input_required`` answer and one per
        ``inputResponses`` entry of the retry, or the single record of
        :meth:`observe`. Call it on the whole stream, requests included: an answer
        is only read as such when its request was seen.
        """
        leg = self.observe(message, direction=direction, protocol_version=protocol_version)
        if leg is not None:
            return [leg]
        if direction == "client_to_server":
            return self._observe_request(message, protocol_version)
        if direction == "server_to_client":
            return self._observe_answer(message, protocol_version)
        return []

    def _observe_request(
        self, message: dict[str, Any], protocol_version: str | None
    ) -> list[dict[str, Any]]:
        method, rpc_id, params = (message.get(k) for k in ("method", "id", "params"))
        if not (isinstance(method, str) and method in MRTR_METHODS):
            return []
        if rpc_id is None or not isinstance(params, dict):
            return []
        call = _call_digest(method, params)
        state = params.get("requestState")
        responses = params.get("inputResponses")
        exchange: _Exchange | None = None
        asked: dict[str, str] = {}
        if state is not None or responses is not None:
            matches = [
                i for i, o in enumerate(self._open)
                if o.call == call and o.request_state == state
            ]
            if len(matches) == 1:
                answered = self._open.pop(matches[0])
                exchange, asked = answered.exchange, answered.asked

        records: list[dict[str, Any]] = []
        if isinstance(responses, dict):
            for key, response in responses.items():
                wanted = asked.get(key) or _response_method(response)
                if wanted is None:
                    continue
                exchange = exchange or _Exchange(exchange_id=new_ulid())
                records.append(self._entry_record(
                    message, wanted, exchange, "client_to_server",
                    key, response, protocol_version,
                ))
            if records and exchange is not None:
                exchange.round += 1

        self._requests[_id_key(rpc_id)] = (call, exchange)
        if len(self._requests) > _MAX_OPEN:
            del self._requests[next(iter(self._requests))]
        return records

    def _observe_answer(
        self, message: dict[str, Any], protocol_version: str | None
    ) -> list[dict[str, Any]]:
        # A request the server sends numbers its ids on its own: it answers nothing.
        if "method" in message or message.get("id") is None:
            return []
        if "result" not in message and "error" not in message:
            return []
        pending = self._requests.pop(_id_key(message["id"]), None)
        result = message.get("result")
        if pending is None or not isinstance(result, dict):
            return []
        if result.get("resultType") != INPUT_REQUIRED_RESULT_TYPE:
            return []
        call, exchange = pending
        exchange = exchange or _Exchange(exchange_id=new_ulid())
        requests = result.get("inputRequests")
        asked: dict[str, str] = {}
        records: list[dict[str, Any]] = []
        for key, entry in (requests.items() if isinstance(requests, dict) else ()):
            method = entry.get("method") if isinstance(entry, dict) else None
            if not (isinstance(method, str) and method in INPUT_METHODS):
                continue
            asked[key] = method
            records.append(self._entry_record(
                message, method, exchange, "server_to_client",
                key, entry.get("params", {}), protocol_version,
            ))
        self._open.append(_Open(call, result.get("requestState"), exchange, asked))
        if len(self._open) > _MAX_OPEN:
            del self._open[0]
        return records

    def _entry_record(
        self,
        message: dict[str, Any],
        method: str,
        exchange: _Exchange,
        direction: str,
        key: str,
        payload: Any,
        protocol_version: str | None,
    ) -> dict[str, Any]:
        typed = direction == "client_to_server" and (
            method == "elicitation/create"
            or _response_method(payload) not in _MACHINE_METHODS
        )
        record = _leg_record(
            message, method, exchange, direction, payload, protocol_version,
            typed=typed,
        )
        record.setdefault("extensions", {})[INPUT_KEY_EXT] = (
            redact_identifiers(key)[:_MAX_KEY_CHARS]
        )
        return record

    def observe(
        self,
        message: dict[str, Any],
        *,
        direction: str,
        protocol_version: str | None = None,
    ) -> dict[str, Any] | None:
        """Return a capture record for a draft SEP-2322 method, or ``None``.

        ``None`` means "not such a message" — every other message type is left
        entirely alone. The 2026-07-28 wire shape is read by :meth:`observe_all`.
        """
        method = message.get("method")
        if method not in (INPUT_REQUIRED, INPUT_RESPONSES):
            return None

        rpc_id = message.get("id")
        if rpc_id is None:
            # A leg with no id cannot be correlated. Capturing it under a
            # fabricated id would invent a grouping that does not exist.
            return None
        key = str(rpc_id)

        exchange = self._by_rpc_id.get(key)
        if exchange is None:
            exchange = _Exchange(exchange_id=new_ulid())
            self._by_rpc_id[key] = exchange

        if method == INPUT_REQUIRED:
            # A second request on the same id opens the next round.
            if exchange.awaiting_response is False and exchange.round > 0:
                pass  # first request of this round
            exchange.awaiting_response = True
        else:
            exchange.awaiting_response = False

        record = _leg_record(
            message, method, exchange, direction,
            message.get("params", {}), protocol_version,
            typed=method == INPUT_RESPONSES,
        )

        # The response closes this round; the next request increments.
        if method == INPUT_RESPONSES:
            exchange.round += 1

        return record
