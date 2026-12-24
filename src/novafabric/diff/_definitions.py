"""Which MCP tool definitions two runs were offered, compared (experimental).

Information, not a difference between the runs: a definition is what the server said
about a tool, and the calls themselves are compared on their own. It takes no part in
the counts, ``has_changes`` or ``complete``, so no gate reads it.

A definition that was not recorded is *not known*. It is never reported as the same or
as changed.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from novafabric._hashutil import is_canonical_digest
from novafabric.capture._tool_codec import MCP_TOOL_DEFINITION_EXT

_SCHEME = "mcp://"
_UNKNOWN_SERVER = "unknown"


@dataclass
class _Seen:
    digests: set[str] = field(default_factory=set)
    #: Calls whose definition is not known.
    unknown_calls: int = 0


#: (server, tool name) -> what the run's calls of it recorded
_Offers = dict[tuple[str, str], _Seen]


def _offers(calls: Sequence[dict[str, Any]], *, observed: bool) -> _Offers:
    """The definitions one run's MCP calls name.

    With *observed* false the records are a replay's copies: their digests say what the
    original run was offered, so none is known for this one.
    """
    out: _Offers = {}
    for call in calls:
        name, provider = call.get("tool_name"), call.get("tool_provider")
        if call.get("transport") != "mcp" or not isinstance(name, str):
            continue
        if not isinstance(provider, str) or not provider.startswith(_SCHEME):
            continue
        seen = out.setdefault((provider[len(_SCHEME):], name), _Seen())
        extensions = call.get("extensions")
        digest = (
            extensions.get(MCP_TOOL_DEFINITION_EXT) if isinstance(extensions, dict) else None
        )
        if observed and isinstance(digest, str) and is_canonical_digest(digest):
            seen.digests.add(digest)
        else:
            seen.unknown_calls += 1
    return out


def compare_definitions(
    calls_a: Sequence[dict[str, Any]],
    calls_b: Sequence[dict[str, Any]],
    *,
    observed_a: bool = True,
    observed_b: bool = True,
) -> dict[str, list[dict[str, Any]]]:
    """``{"changed", "same", "not_known"}``: the tools both runs called, by server and name.

    Empty when they share no MCP tool. *Changed* means that the known digests of the two
    runs differ, which includes a definition that changed during one of them. A tool of a
    server that did not say who it is cannot be told to be the same tool: *not known*.
    """
    a = _offers(calls_a, observed=observed_a)
    b = _offers(calls_b, observed=observed_b)
    names_a, names_b = {name for _, name in a}, {name for _, name in b}
    unnamed = {name for server, name in (*a, *b) if server == _UNKNOWN_SERVER}
    out: dict[str, list[dict[str, Any]]] = {"changed": [], "same": [], "not_known": []}
    for server, name in sorted(a.keys() | b.keys()):
        before, after = a.get((server, name), _Seen()), b.get((server, name), _Seen())
        entry: dict[str, Any] = {"server": server, "tool_name": name}
        if server != _UNKNOWN_SERVER and (server, name) in a and (server, name) in b:
            if before.digests and after.digests:
                entry["before"] = sorted(before.digests)
                entry["after"] = sorted(after.digests)
                kind = "same" if before.digests == after.digests else "changed"
            else:
                kind = "not_known"
        elif name in unnamed and name in names_a and name in names_b:
            kind = "not_known"
        else:
            continue  # called in one run only: listed as an added or removed call
        entry["unknown_calls"] = {"a": before.unknown_calls, "b": after.unknown_calls}
        out[kind].append(entry)
    return out if any(out.values()) else {}
