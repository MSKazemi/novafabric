"""What an MCP server says about itself and its tools, for the tool-call records.

MCP gives a tool no version of its own, so the only evidence of *which* tool a
name stood for is the definition the server offered in ``tools/list``. The hook
and both ``nova mcp-proxy`` transports digest it here, the same way, and store the
digest only: a description or schema is the server's text and is not kept.

Redacting a definition before it is digested runs every secret rule on every string,
about 4 s of CPU per MB, so a listing is not digested when it arrives. Its definitions
are kept in memory, bounded, and the one a call names is digested once, on capture's
worker thread, while the call is under way.

No IO, and nothing here raises for what a server sent.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
import weakref
from dataclasses import dataclass, field
from typing import Any, Final

from novafabric.capture._locks import CaptureLock, defer
from novafabric.capture.secrets import redact_json_strings
from novafabric.mcp.exchanges import payload_digest

#: Stored when it is not known which definition the server offered for the call.
UNKNOWN_DEFINITION: Final[str] = "unknown"

#: ``_meta`` key under which a result carries the server's identity (MCP 2026-07-28,
#: which has no ``initialize`` handshake to give it).
SERVER_INFO_META: Final[str] = "io.modelcontextprotocol/serverInfo"

#: Listings kept per server, one for each page.
_MAX_LISTINGS: Final[int] = 64
#: Characters of names and definitions kept per server, over all listings. What does not
#: fit in one listing is not known, and older listings are dropped.
_MAX_KEPT_CHARS: Final[int] = 8_000_000
#: Counted for each tool beside its text, so that many tiny ones are bounded too.
_TOOL_OVERHEAD_CHARS: Final[int] = 400
#: A longer name is not kept, so its definition is not known.
_MAX_NAME_CHARS: Final[int] = 256
#: Characters kept of a server's name, version or protocol version: every record of a
#: call repeats them.
_MAX_IDENTITY_CHARS: Final[int] = 256
#: A longer definition is not digested: this much is about a quarter of a second of CPU.
_MAX_DEFINITION_CHARS: Final[int] = 64_000
#: Definitions waiting for the worker, per server.
_MAX_JOBS: Final[int] = 8
#: The longest a record waits for its digest. The call itself never does.
WAIT_S: Final[float] = 0.05


class _Definition:
    """One tool definition: its text until it is digested, then only the digest."""

    __slots__ = ("__weakref__", "digest", "text")

    def __init__(self, text: str, digest: str | None = None) -> None:
        self.text = text
        self.digest = digest


@dataclass
class _Listing:
    """One ``tools/list`` request and what is known of its answer."""

    ticket: int
    #: Asked for without a cursor: it starts a new list, so a tool that is on none of
    #: its pages is not offered any more.
    first: bool
    #: ``asked``, ``arrived`` (being read here), ``read``, or ``unread``.
    state: str = "asked"
    tools: dict[str, _Definition] = field(default_factory=dict)
    #: Some of its tools were not kept.
    partial: bool = False
    chars: int = 0


class ToolOffers:
    """The definitions one server offered, in the order they were asked for.

    A call names the definition from the last list *requested* before it. The proxy
    forwards an answer before it reads it, and a server may answer out of order: going
    by what had been read would name an earlier definition. So a listing counts from the
    moment it is asked for, and until it has been read the definition is not known.
    Thread-safe.
    """

    def __init__(self) -> None:
        self._lock = CaptureLock()
        self._clock = 0
        #: By ticket, oldest first.
        self._listings: list[_Listing] = []
        #: Equal definitions of several listings are kept, and digested, once.
        self._known: weakref.WeakValueDictionary[bytes, _Definition] = (
            weakref.WeakValueDictionary()
        )
        #: Handed to the worker. A forked child has none of them.
        self._jobs: set[_Definition] = set()
        self._pid = os.getpid()

    def ticket(self) -> int:
        """The place in the order of a request that is about to be sent."""
        with self._lock:
            self._clock += 1
            return self._clock

    def ask(self, *, first: bool) -> int:
        """The ticket of a ``tools/list`` about to be sent, *first* without a cursor."""
        with self._lock:
            self._clock += 1
            self._listings.append(_Listing(self._clock, first))
            self._trim()
            return self._clock

    def arrived(self, ticket: int) -> None:
        """The answer to the listing at *ticket* is here and is about to be read."""
        with self._lock:
            listing = self._at(ticket)
            if listing is not None and listing.state == "asked":
                listing.state = "arrived"

    def note(self, ticket: int, result: Any) -> None:
        """Add the wire-form *result* of the listing at *ticket*.

        Anything but a readable list of tools (``None`` for an answer over the recording
        limit, an error, a malformed one) leaves what the server offers not known.
        """
        tools = result.get("tools") if isinstance(result, dict) else None
        kept: dict[str, _Definition] = {}
        partial, chars = False, 0
        for tool in tools if isinstance(tools, list) else []:
            name = tool.get("name") if isinstance(tool, dict) else None
            if not isinstance(name, str):
                continue
            if len(name) > _MAX_NAME_CHARS or chars >= _MAX_KEPT_CHARS:
                partial = True
                continue
            kept[name] = definition = self._definition(tool)
            chars += len(name) + len(definition.text) + _TOOL_OVERHEAD_CHARS
        with self._lock:
            listing = self._at(ticket)
            if listing is None:
                return  # dropped: this many listings were asked for since
            # Two listings of one HTTP batch share a ticket.
            unread = listing.state == "unread" or not isinstance(tools, list)
            listing.state = "unread" if unread else "read"
            listing.tools = {} if unread else {**listing.tools, **kept}
            listing.partial = listing.partial or partial
            listing.chars += chars
            self._trim()

    def prepare(self, name: Any, *, before: int) -> None:
        """Have the definition of *name* digested while the call at *before* runs."""
        with self._lock:
            found = self._find(name, before)
            if isinstance(found, _Definition):
                self._submit(found)

    def digest(self, name: Any, *, before: int, wait_s: float | None = None) -> str:
        """The digest of the definition of *name* last asked for ahead of *before*.

        Waits up to *wait_s* (:data:`WAIT_S`) for one that is being read or digested.
        Never on an event loop: :meth:`digest_async` is for that.
        """
        wait = WAIT_S if wait_s is None else wait_s
        start = time.monotonic()
        while True:
            spent = time.monotonic() - start
            found = self._look(name, before, in_vain=0 < wait <= spent)
            if found is not None:
                return found
            if spent >= wait:
                return UNKNOWN_DEFINITION
            time.sleep(0.001)

    async def digest_async(self, name: Any, *, before: int) -> str:
        """:meth:`digest` for a coroutine: the event loop runs on while this one waits.

        One that is ready is given at once. A cancellation while it waits is raised;
        a loop it cannot wait on gives ``unknown``.
        """
        start = time.monotonic()
        while True:
            spent = time.monotonic() - start
            found = self._look(name, before, in_vain=spent >= WAIT_S)
            if found is not None:
                return found
            if spent >= WAIT_S:
                return UNKNOWN_DEFINITION
            try:
                import anyio  # noqa: PLC0415 -- the MCP SDK runs on it, on asyncio or trio

                await anyio.sleep(0.001)
            except Exception:  # noqa: BLE001 -- never the workload's error
                return UNKNOWN_DEFINITION

    def settle(self, names: list[Any], *, before: int) -> None:
        """Wait, :data:`WAIT_S` at most for all of them, for the digests of *names*."""
        deadline = time.monotonic() + WAIT_S
        for name in names:
            self.digest(name, before=before, wait_s=max(0.0, deadline - time.monotonic()))

    def _look(self, name: Any, before: int, *, in_vain: bool) -> str | None:
        """The digest or ``unknown``; ``None`` while it is still worth waiting for."""
        with self._lock as held:
            found = self._find(name, before) if held else None
            if found is None:
                return UNKNOWN_DEFINITION
            if isinstance(found, _Definition):
                if found.digest is not None:
                    return found.digest
                self._submit(found)
            elif in_vain:
                # The next call does not wait for this listing again.
                found.state = "asked"
        return None

    # The rest runs under the lock, but for `_definition` and `_run`.

    def _at(self, ticket: int) -> _Listing | None:
        return next((x for x in reversed(self._listings) if x.ticket == ticket), None)

    def _trim(self) -> None:
        """Drop the oldest listings; a call that would need one reads ``unknown``."""
        chars = sum(listing.chars for listing in self._listings)
        while len(self._listings) > 1 and (
            len(self._listings) > _MAX_LISTINGS or chars > _MAX_KEPT_CHARS
        ):
            chars -= self._listings.pop(0).chars

    def _find(self, name: Any, before: int) -> _Definition | _Listing | None:
        """The definition offered; the listing to wait for; or ``None``, not known.

        From the last page back to the first one of that list, and never beyond it: a tool
        that is missing from the current list has no definition, whatever it once had.
        """
        if not isinstance(name, str) or len(name) > _MAX_NAME_CHARS:
            return None
        for listing in reversed(self._listings):
            if listing.ticket >= before:
                continue
            if listing.state == "arrived":
                return listing
            if listing.state != "read":
                return None
            if name in listing.tools:
                return listing.tools[name]
            if listing.first or listing.partial:
                return None
        return None

    def _definition(self, tool: dict[str, Any]) -> _Definition:
        try:
            text = json.dumps(tool, sort_keys=True, separators=(",", ":"))
        except (TypeError, ValueError, RecursionError):
            return _Definition("", UNKNOWN_DEFINITION)  # offered, but not digestible
        if len(text) > _MAX_DEFINITION_CHARS:
            return _Definition("", UNKNOWN_DEFINITION)
        with self._lock:
            return self._known.setdefault(
                hashlib.sha256(text.encode()).digest(), _Definition(text)
            )

    def _submit(self, definition: _Definition) -> None:
        if self._pid != os.getpid():
            self._pid = os.getpid()
            self._jobs = set()
        if definition.digest is None and definition not in self._jobs:
            if len(self._jobs) < _MAX_JOBS:
                self._jobs.add(definition)
                defer(self._run, definition)

    def _run(self, definition: _Definition) -> None:
        """Digest one definition, on the worker and outside the lock.

        It is redacted first, as every stored digest's input is: a detected secret must
        leave no digest to test guesses against.
        """
        try:
            digest = payload_digest(redact_json_strings(json.loads(definition.text)))
        except Exception:  # noqa: BLE001 -- a definition that cannot be read is not known
            digest = UNKNOWN_DEFINITION
        with self._lock:
            definition.digest, definition.text = digest, ""
            self._jobs.discard(definition)


def identity_text(value: Any) -> str | None:
    """A name or version a server gave in a handshake, bounded; ``None`` for none.

    A longer text is cut, and ends in ``…`` to say so.
    """
    if not isinstance(value, str) or not value:
        return None
    if len(value) <= _MAX_IDENTITY_CHARS:
        return value
    return value[: _MAX_IDENTITY_CHARS - 1] + "…"


def describes_session(result: Any) -> bool:
    """Whether *result* answers for the session (``initialize``, ``server/discover``,
    ``tools/list``) and not for one call. Replay sees these and no recorded call's."""
    return isinstance(result, dict) and any(
        key in result for key in ("protocolVersion", "supportedVersions", "tools")
    )


def server_identity(result: Any) -> tuple[str | None, str | None]:
    """The server's own ``(name, version)`` in a *result*, as :func:`identity_text`."""
    if not isinstance(result, dict):
        return None, None
    info = result.get("serverInfo")
    if not isinstance(info, dict):
        meta = result.get("_meta")
        info = meta.get(SERVER_INFO_META) if isinstance(meta, dict) else None
    if not isinstance(info, dict):
        return None, None
    return identity_text(info.get("name")), identity_text(info.get("version"))
