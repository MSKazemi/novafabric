"""What an MCP server says about itself and its tools, for the tool-call records.

MCP gives a tool no version of its own, so the only evidence of *which* tool a
name stood for is the definition the server offered in ``tools/list``. The hook
and both ``nova mcp-proxy`` transports digest it here, the same way, and store the
digest only: a description or schema is the server's text and is not kept.

No IO, and nothing here raises for what a server sent.
"""

from __future__ import annotations

import threading
from typing import Any, Final

from novafabric.capture.secrets import redact_json_strings
from novafabric.mcp.exchanges import payload_digest

#: Stored when the server offered no definition of the tool before the call.
UNKNOWN_DEFINITION: Final[str] = "unknown"

#: ``_meta`` key under which a result carries the server's identity (MCP 2026-07-28,
#: which has no ``initialize`` handshake to give it).
SERVER_INFO_META: Final[str] = "io.modelcontextprotocol/serverInfo"

#: Listings kept apart per server; older ones are merged, up to so many tools.
_MAX_LISTINGS: Final[int] = 64
_MAX_TOOLS: Final[int] = 10_000


def offered_digests(result: Any) -> dict[str, str]:
    """Tool name to definition digest, for one ``tools/list`` *result* in wire form.

    The definition is redacted first, as every stored digest's input is: a detected
    secret must leave no digest to test guesses against.
    """
    tools = result.get("tools") if isinstance(result, dict) else None
    offered: dict[str, str] = {}
    for tool in tools if isinstance(tools, list) else []:
        name = tool.get("name") if isinstance(tool, dict) else None
        if not isinstance(name, str):
            continue
        try:
            offered[name] = payload_digest(redact_json_strings(tool))
        except (TypeError, ValueError, RecursionError):
            # Offered, but not digestible: an earlier digest no longer holds.
            offered[name] = UNKNOWN_DEFINITION
    return offered


class ToolOffers:
    """The definitions one server offered, in the order they were asked for.

    A call names the definition from the last listing *requested* before it. The proxy
    forwards an answer before it reads it, so the next call can be sent while the
    listing is still being digested: going by when the digest was ready would name the
    earlier definition, or none. Thread-safe.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._clock = 0
        #: ``(ticket, digests)`` of the latest listings, by ticket; ``None`` for one
        #: that was not read.
        self._recent: list[tuple[int, dict[str, str] | None]] = []
        self._older: dict[str, str] = {}

    def ticket(self) -> int:
        """The place in the order of a request that is about to be sent."""
        with self._lock:
            self._clock += 1
            return self._clock

    def note(self, ticket: int, digests: dict[str, str] | None) -> None:
        """Add the listing requested at *ticket*, ``None`` if it could not be read."""
        with self._lock:
            self._recent.append((ticket, digests))
            self._recent.sort(key=lambda listing: listing[0])
            while len(self._recent) > _MAX_LISTINGS:
                _ticket, oldest = self._recent.pop(0)
                self._older = {} if oldest is None else {**self._older, **oldest}
            for name in list(self._older)[: max(0, len(self._older) - _MAX_TOOLS)]:
                del self._older[name]

    def digest(self, name: str, *, before: int) -> str:
        """The digest of the definition of *name* last asked for ahead of *before*.

        A listing comes in pages, so one that does not hold the name is passed over.
        One that was not read ends the search: what it offered is not known.
        """
        with self._lock:
            for ticket, digests in reversed(self._recent):
                if ticket >= before:
                    continue
                if digests is None:
                    return UNKNOWN_DEFINITION
                if name in digests:
                    return digests[name]
            return self._older.get(name, UNKNOWN_DEFINITION)


def server_identity(result: Any) -> tuple[str | None, str | None]:
    """The server's own ``(name, version)`` in a *result*, ``None`` where not given."""
    if not isinstance(result, dict):
        return None, None
    info = result.get("serverInfo")
    if not isinstance(info, dict):
        meta = result.get("_meta")
        info = meta.get(SERVER_INFO_META) if isinstance(meta, dict) else None
    if not isinstance(info, dict):
        return None, None
    name, version = info.get("name"), info.get("version")
    return (
        name if isinstance(name, str) and name else None,
        version if isinstance(version, str) and version else None,
    )
