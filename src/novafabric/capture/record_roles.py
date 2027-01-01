"""Logical vs transport model-call records (ADR-0305).

An OpenAI/Anthropic SDK call is recorded twice in ``model-calls.jsonl``: once
by the SDK hook (the *logical* call, with the parsed response) and once per
HTTP attempt by the wire hook underneath it (``httpx``; written first, no
response). Both are kept -- the wire records are evidence of retries and of
what went over the wire -- but only the logical record is a model call.

Marker (additive, optional, in the record's ``extensions``):

* ``io.novafabric.record_role``: ``"logical"`` | ``"transport"``.
* ``io.novafabric.logical_call_id``: the ``model_call_id`` of the logical call
  the record belongs to. On a logical record it is its own ``model_call_id``;
  on a transport record it is the covering SDK record's id, so every retry of
  one SDK call maps to one logical call.

``nova api-proxy`` records no marker either. When its client is itself captured,
the two hold the same provider reply: the proxy's record is then classified as a
transport record of the client's call (:func:`_proxy_links`), in any capsule.

A record without the marker is otherwise logical, except in a capsule written before
ADR-0305 (no record carries the marker), where :func:`classify_model_calls`
recognises the old duplicate shape -- see :func:`_legacy_transport_links`.

Consumers that count or iterate model calls use :func:`logical_model_calls`
(or :func:`count_logical_model_calls_in_file`); evidence surfaces that hash,
scan, redact or bundle the file keep reading every record.

Capture side: the SDK hooks wrap the SDK call in :func:`sdk_call_scope`; the
wire hooks call :func:`stamp_wire_record`, which marks the record transport
while a scope is active (retries all land inside it) and logical otherwise
(raw ``httpx``, non-SDK clients). A ``ContextVar`` follows the call through
``asyncio`` tasks, so async SDK calls are covered too.
"""

from __future__ import annotations

import hashlib
import json
from bisect import bisect_right
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
from heapq import heappop, heappush
from itertools import accumulate
from pathlib import Path
from typing import Any, TypeVar

from novafabric._capsule_fs import read_capsule_text_or_none, read_required_capsule_member
from novafabric._lines import split_lines

#: Reverse-DNS extension key naming the record's role.
RECORD_ROLE_EXT = "io.novafabric.record_role"
#: Reverse-DNS extension key linking a record to its logical call.
LOGICAL_CALL_ID_EXT = "io.novafabric.logical_call_id"

ROLE_LOGICAL = "logical"
ROLE_TRANSPORT = "transport"

#: Extension key the SDK hooks write on their records (ADR-0304). Duplicated
#: here (not imported from the hooks package) to keep this module import-light.
_API_SURFACE_EXT = "io.novafabric.api_surface"
#: Extension keys of ``nova api-proxy`` and Ollama records, duplicated likewise.
_CAPTURE_METHOD_EXT = "io.novafabric.capture_method"
_API_PROXY = "api-proxy"
_OLLAMA_FINAL_EXT = "io.novafabric.ollama.final"

_T = TypeVar("_T")

# The logical call id of the SDK call currently in progress, or None.
_current_sdk_call: ContextVar[str | None] = ContextVar(
    "novafabric_current_sdk_call", default=None
)


# ── capture side ─────────────────────────────────────────────────────────────


@contextmanager
def sdk_call_scope(logical_call_id: str) -> Iterator[str]:
    """Mark the enclosed code as one logical SDK call.

    Every wire record written inside the scope becomes a transport record of
    ``logical_call_id``. Restored on exit (including on exceptions), so nested
    and concurrent calls do not leak into each other.
    """
    token = _current_sdk_call.set(logical_call_id)
    try:
        yield logical_call_id
    finally:
        with suppress(ValueError):  # closed from another context
            _current_sdk_call.reset(token)


def current_sdk_call_id() -> str | None:
    """The logical call id of the enclosing SDK call, or None outside one."""
    return _current_sdk_call.get()


def _extensions(record: dict[str, Any]) -> dict[str, Any]:
    ext = record.get("extensions")
    if not isinstance(ext, dict):
        ext = {}
        record["extensions"] = ext
    return ext


def stamp_logical_record(record: dict[str, Any]) -> dict[str, Any]:
    """Mark ``record`` as a logical model call (links to itself). Returns it."""
    ext = _extensions(record)
    ext[RECORD_ROLE_EXT] = ROLE_LOGICAL
    ext[LOGICAL_CALL_ID_EXT] = str(record.get("model_call_id") or "")
    return record


def stamp_wire_record(record: dict[str, Any]) -> dict[str, Any]:
    """Mark a wire-hook record: transport inside an SDK call, logical outside.

    Never raises into the caller (capture must not fail the workload).
    """
    try:
        logical = current_sdk_call_id()
        if logical is None:
            return stamp_logical_record(record)
        ext = _extensions(record)
        ext[RECORD_ROLE_EXT] = ROLE_TRANSPORT
        ext[LOGICAL_CALL_ID_EXT] = logical
    except Exception:  # noqa: BLE001 -- capture must never fail the workload
        pass
    return record


# ── read side ────────────────────────────────────────────────────────────────


def _ext(record: Mapping[str, Any]) -> Mapping[str, Any]:
    ext = record.get("extensions")
    return ext if isinstance(ext, Mapping) else {}


def marked_role(record: Any) -> str | None:
    """The role the record's marker states, or None when it carries none."""
    if not isinstance(record, Mapping):
        return None
    role = _ext(record).get(RECORD_ROLE_EXT)
    return role if role in (ROLE_LOGICAL, ROLE_TRANSPORT) else None


def is_transport_record(record: Any) -> bool:
    """True when the record's own marker says it is transport.

    Marker-only: for a whole capsule (including the pre-ADR-0305 fallback and
    orphaned transport records) use :func:`logical_model_calls`.
    """
    return marked_role(record) == ROLE_TRANSPORT


def as_counted(record: dict[str, Any]) -> dict[str, Any]:
    """*record*, re-marked logical if it is marked transport; else unchanged.

    For a whole-file reader handing a promoted record (see :class:`RecordRole`)
    to a consumer that only sees one record and would drop it on its marker.
    Returns a copy; pass only records that count.
    """
    if not is_transport_record(record):
        return record
    return {**record, "extensions": {**_ext(record), RECORD_ROLE_EXT: ROLE_LOGICAL}}


@dataclass(frozen=True)
class RecordRole:
    """How one ``model-calls.jsonl`` record counts.

    ``counts`` is True for exactly one record per logical call. A transport
    record whose logical record is absent (the SDK record was never written,
    e.g. the call was cancelled) is *promoted*: its last attempt counts, so a
    call that left only wire evidence is never dropped from a count.
    """

    role: str
    logical_call_id: str | None
    counts: bool
    inferred: bool = False


def _parse_ts(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _request_key(record: Mapping[str, Any]) -> str:
    """Equal for equal requests. Unescaped, which keeps a long request of
    non-ASCII text several times smaller."""
    return json.dumps(
        [record.get("gen_ai.request.model"), record.get("gen_ai.request.messages")],
        sort_keys=True,
        default=str,
        ensure_ascii=False,
    )


#: Token counts of a reply. The wire copies written before ADR-0305 hold zeros.
_TOKEN_COUNT_KEYS = ("gen_ai.usage.input_tokens", "gen_ai.usage.output_tokens")


def _is_wire_shaped(record: Mapping[str, Any]) -> bool:
    """The pre-ADR-0305 wire record: no response, no SDK markers, no error.

    A record that counts tokens had a response. An imported trace can state them and
    nothing else of the reply, and must not be read as a copy of another call."""
    ext = _ext(record)
    if _API_SURFACE_EXT in ext:
        return False
    if any(record.get(key) for key in _TOKEN_COUNT_KEYS):
        return False
    if record.get("gen_ai.response.choices"):
        return False
    return not any(
        k in record
        for k in ("gen_ai.response.id", "error", "nova.streaming",
                  "gen_ai.response.finish_reasons")
    )


_Span = tuple[datetime | None, datetime | None]


def _span(record: Any) -> _Span:
    """The parsed start and finish of *record*; ``None`` for what it lacks.

    Read once per record: a timestamp is capsule data of any length, and the
    matching below compares each record with many others."""
    if not isinstance(record, Mapping):
        return None, None
    return _parse_ts(record.get("started_at")), _parse_ts(record.get("finished_at"))


def _contains(outer: _Span, inner: _Span) -> bool | None:
    """True/False when both records carry parseable timestamps, else None."""
    (o_start, o_end), (i_start, i_end) = outer, inner
    if None in (o_start, o_end, i_start, i_end):
        return None
    try:
        return o_start <= i_start and i_end <= o_end  # type: ignore[operator]
    except TypeError:  # naive vs aware
        return None


def _legacy_transport_links(records: Sequence[Any]) -> dict[int, str]:
    """Pre-ADR-0305 capsules: index of each wire duplicate -> its SDK record id.

    A record is a wire duplicate when it is wire-shaped (no response, no SDK
    surface marker, no error block) and a LATER record that is not wire-shaped
    carries the same request (model + messages) and either encloses it in time
    (both timestamps parse) or -- without timestamps -- follows it with only
    wire-shaped copies of the same request in between (retries). Anything less
    certain is left logical: the fallback never under-counts.
    """
    n = len(records)
    wire = [isinstance(r, Mapping) and _is_wire_shaped(r) for r in records]
    keys = [_request_key(r) if isinstance(r, Mapping) else None for r in records]
    # Candidate SDK records per request key, in file order.
    groups: dict[str, list[int]] = {}
    for j, r in enumerate(records):
        if isinstance(r, Mapping) and not wire[j]:
            groups.setdefault(str(keys[j]), []).append(j)
    # brk[i]: first index after i that is NOT a wire-shaped copy of i's request.
    brk = [n] * n
    for i in range(n - 2, -1, -1):
        same = wire[i + 1] and keys[i + 1] == keys[i]
        brk[i] = brk[i + 1] if same else i + 1

    spans = [_span(r) for r in records]
    links: dict[int, str] = {}
    for i in range(n):
        if not wire[i]:
            continue
        cands = groups.get(str(keys[i]), [])
        for j in cands[bisect_right(cands, i):]:
            enclosed = _contains(spans[j], spans[i])
            if enclosed is False:
                continue
            if enclosed is None and j > brk[i]:
                break
            cid = records[j].get("model_call_id")
            if isinstance(cid, str) and cid:
                links[i] = cid
            break
    return links


def is_api_proxy_record(record: Any) -> bool:
    """True for a model-call record ``nova api-proxy`` wrote."""
    return isinstance(record, Mapping) and _ext(record).get(_CAPTURE_METHOD_EXT) == _API_PROXY


def _reply_identity(record: Mapping[str, Any]) -> str | None:
    """What names the provider reply a record holds, the same in every record of
    that reply: the response id, or for Ollama, which has none, the creation time
    and counters of its final object."""
    response_id = record.get("gen_ai.response.id")
    if isinstance(response_id, str) and response_id:
        return json.dumps(["id", response_id])
    final = _ext(record).get(_OLLAMA_FINAL_EXT)
    if isinstance(final, Mapping):
        created = final.get("created_at")
        if isinstance(created, str) and created:
            return json.dumps(
                ["ollama", created, final.get("total_duration"), final.get("eval_count")],
                default=str,
            )
    return None


def _failed(record: Mapping[str, Any]) -> bool:
    return bool(record.get("status", "success") != "success")


def _made_during(clients: Sequence[tuple[datetime, datetime, int]],
                 proxies: Sequence[tuple[datetime, int]]) -> Iterator[tuple[int, int]]:
    """``(proxy index, client index)``, one to one: each proxy start gets the
    client call running then that ends first."""
    waiting = sorted(clients)
    running: list[tuple[datetime, int]] = []
    taken = 0
    for start, i in sorted(proxies):
        while taken < len(waiting) and waiting[taken][0] <= start:
            heappush(running, (waiting[taken][1], waiting[taken][2]))
            taken += 1
        while running and running[0][0] < start:
            heappop(running)
        if running:
            yield i, heappop(running)[1]


def _proxy_links(records: Sequence[Any], transport: Mapping[int, str]) -> dict[int, str]:
    """Index of each ``nova api-proxy`` record of a call its client recorded too
    -> the id of the client's record.

    A pair holds the same reply (:func:`_reply_identity`) and the client's call
    was running when the proxy received the request, one to one. A failed proxy
    record has no reply to compare: it is an attempt of a client call of the same
    request that was running then and either failed or has its answered record
    among the pairs (a client retries inside one call). Anything less certain is
    left as a call of its own: this never under-counts on a guess.
    """
    proxies = [
        i for i, r in enumerate(records) if i not in transport and is_api_proxy_record(r)
    ]
    if not proxies:
        return {}
    clients: dict[int, tuple[datetime, datetime]] = {}
    for i, r in enumerate(records):
        if i in transport or not isinstance(r, Mapping) or is_api_proxy_record(r):
            continue
        start, end = _span(r)
        cid = r.get("model_call_id")
        # Aware times only: they are compared with one another.
        if isinstance(cid, str) and cid and start and end and start.tzinfo and end.tzinfo:
            clients[i] = (start, end)
    starts: dict[int, datetime] = {}
    for i in proxies:
        start = _span(records[i])[0]
        if start and start.tzinfo:
            starts[i] = start

    by_reply: dict[str, tuple[list[tuple[datetime, datetime, int]],
                              list[tuple[datetime, int]]]] = {}
    for i, (start, end) in clients.items():
        identity = _reply_identity(records[i])
        if identity is not None:
            by_reply.setdefault(identity, ([], []))[0].append((start, end, i))
    for i, start in starts.items():
        identity = _reply_identity(records[i])
        if identity is not None and identity in by_reply:
            by_reply[identity][1].append((start, i))
    pairs: dict[int, int] = {}
    for candidates, asked in by_reply.values():
        pairs.update(_made_during(candidates, asked))

    attempts = [i for i in starts if i not in pairs and _failed(records[i])]
    if attempts:
        answered = set(pairs.values())
        by_request: dict[str, list[tuple[datetime, datetime, int]]] = {}
        for i, (start, end) in clients.items():
            if i in answered or _failed(records[i]):
                by_request.setdefault(_request_key(records[i]), []).append((start, end, i))
        # Per request: the starts in order, and for each the latest end so far.
        latest: dict[str, tuple[list[datetime], list[tuple[datetime, int]]]] = {}
        for key, calls in by_request.items():
            calls.sort()
            latest[key] = (
                [start for start, _, _ in calls],
                list(accumulate(((end, i) for _, end, i in calls), max)),
            )
        for i in attempts:
            found = latest.get(_request_key(records[i]))
            if found is None:
                continue
            at = bisect_right(found[0], starts[i]) - 1
            if at >= 0 and found[1][at][0] >= starts[i]:
                pairs[i] = found[1][at][1]
    return {i: str(records[client]["model_call_id"]) for i, client in pairs.items()}


def legacy_link_pairs(records: Sequence[Any]) -> int:
    """The most record pairs :func:`classify_model_calls` can compare on *records*:
    wire copies times later candidates of the same request, in a capsule with no
    role marker."""
    if any(marked_role(r) is not None for r in records):
        return 0
    wire: Counter[str] = Counter()
    other: Counter[str] = Counter()
    for record in records:
        if isinstance(record, Mapping):
            (wire if _is_wire_shaped(record) else other)[_fixed_size(_request_key(record))] += 1
    return sum(count * other[key] for key, count in wire.items())


def counts_whatever_else(record: Mapping[str, Any]) -> bool:
    """True when :func:`classify_model_calls` counts *record* in any stream.

    For a reader that looks for one call and can then stop. A record marked
    transport, and an unmarked one shaped like the old wire duplicate, depend on
    the other records.
    """
    role = marked_role(record)
    return role == ROLE_LOGICAL or (
        role is None and not _is_wire_shaped(record) and not is_api_proxy_record(record)
    )


def classify_model_calls(
    records: Sequence[Any], *, pair_proxy: bool = True
) -> list[RecordRole]:
    """The role of every record, in order (see :class:`RecordRole`).

    A capsule in which any record carries the role marker is classified by
    markers alone (unmarked records there are logical: adapter and OTel-ingest
    records). A capsule with no marker at all predates ADR-0305 and goes through
    :func:`_legacy_transport_links`. In both, :func:`_proxy_links` then pairs
    ``nova api-proxy`` records with the captured client's own, unless *pair_proxy*
    is false.
    """
    marked = any(marked_role(r) is not None for r in records)
    links: dict[int, str]
    if marked:
        links = {}
        for i, r in enumerate(records):
            if marked_role(r) == ROLE_TRANSPORT:
                links[i] = str(_ext(r).get(LOGICAL_CALL_ID_EXT) or "")
    else:
        links = _legacy_transport_links(records)
    proxied = _proxy_links(records, links) if pair_proxy else {}
    if proxied:
        # What the proxy's own HTTP client recorded belongs to the client's call too.
        client_of = {
            str(records[i].get("model_call_id")): client for i, client in proxied.items()
        }
        links = {i: client_of.get(target, target) for i, target in links.items()}
        links.update(proxied)

    present: set[str] = set()
    for i, r in enumerate(records):
        if i not in links and isinstance(r, Mapping):
            cid = r.get("model_call_id")
            if isinstance(cid, str) and cid:
                present.add(cid)
    # Orphaned transport records: promote the LAST attempt of each logical id.
    last_orphan: dict[str, int] = {}
    for i, target in links.items():
        if target not in present:
            last_orphan[target] = i

    roles: list[RecordRole] = []
    for i, r in enumerate(records):
        if i in links:
            target = links[i]
            roles.append(RecordRole(
                ROLE_TRANSPORT, target or None,
                counts=last_orphan.get(target) == i, inferred=not marked,
            ))
            continue
        cid = r.get("model_call_id") if isinstance(r, Mapping) else None
        linked = _ext(r).get(LOGICAL_CALL_ID_EXT) if isinstance(r, Mapping) else None
        roles.append(RecordRole(
            ROLE_LOGICAL,
            str(linked or cid) if (linked or cid) else None,
            counts=True,
        ))
    return roles


def _fixed_size(text: str) -> str:
    """A digest of *text*; ``""`` stays empty, as callers test for that."""
    if not text:
        return ""
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def role_projection(record: Mapping[str, Any]) -> dict[str, Any]:
    """The little of *record* that :func:`classify_model_calls` reads.

    Classifying the projections gives the roles of the records, for a reader that
    does not keep the records. A projection has a fixed size whatever the record
    holds: the request and the ids are digests, which keep equal values equal, and
    a time is rewritten from what it parses to.
    """
    ext = _ext(record)
    slim_ext: dict[str, Any] = {}
    if RECORD_ROLE_EXT in ext:
        slim_ext[RECORD_ROLE_EXT] = marked_role(record)
    if LOGICAL_CALL_ID_EXT in ext:
        slim_ext[LOGICAL_CALL_ID_EXT] = _fixed_size(
            str(ext.get(LOGICAL_CALL_ID_EXT) or "")
        )
    if _API_SURFACE_EXT in ext:
        slim_ext[_API_SURFACE_EXT] = True
    if is_api_proxy_record(record):
        slim_ext[_CAPTURE_METHOD_EXT] = _API_PROXY
    final = ext.get(_OLLAMA_FINAL_EXT)
    if isinstance(final, Mapping) and isinstance(final.get("created_at"), str):
        identity = _reply_identity({"extensions": {_OLLAMA_FINAL_EXT: final}})
        if identity is not None:
            slim_ext[_OLLAMA_FINAL_EXT] = {"created_at": _fixed_size(identity)}
    slim: dict[str, Any] = {
        "extensions": slim_ext,
        "gen_ai.request.messages": _fixed_size(_request_key(record)),
    }
    cid = record.get("model_call_id")
    if isinstance(cid, str):
        slim["model_call_id"] = _fixed_size(cid)
    for key in ("started_at", "finished_at"):
        parsed = _parse_ts(record.get(key))
        if parsed is not None:
            slim[key] = parsed.isoformat()
    for key in _TOKEN_COUNT_KEYS:
        if record.get(key):
            slim[key] = True
    if record.get("gen_ai.response.choices"):
        slim["gen_ai.response.choices"] = True
    for key in ("gen_ai.response.id", "error", "nova.streaming",
                "gen_ai.response.finish_reasons"):
        if key in record:
            slim[key] = True
    response_id = record.get("gen_ai.response.id")
    if isinstance(response_id, str) and response_id:
        slim["gen_ai.response.id"] = _fixed_size(response_id)
    if "status" in record:
        slim["status"] = "error" if _failed(record) else "success"
    return slim


def logical_model_calls(records: Iterable[_T]) -> list[_T]:
    """The records that are model calls, in recorded order (one per call)."""
    items = list(records)
    return [r for r, role in zip(items, classify_model_calls(items)) if role.counts]


def count_logical_model_calls(records: Iterable[Any]) -> int:
    """Number of logical model calls among ``records``."""
    return sum(1 for role in classify_model_calls(list(records)) if role.counts)


def _read_lines(path: Path, *, required: bool = False) -> list[Any]:
    """Every non-blank line, parsed; a malformed line is kept as the raw string.

    Malformed includes a line nested deeper than ``json.loads`` can decode,
    which raised ``RecursionError`` out of every reader (``nova capture``'s
    ``model_call_count`` included) before it was treated like any other.

    *path* is a capsule stream (``<capsule>/model-calls.jsonl``). It is opened
    without following a link and refused if it is not a regular file, so a
    planted ``model-calls.jsonl -> ~/.aws/credentials`` reads as no records.
    With *required* (a reader whose output claims to be complete) such a
    stream raises :class:`~novafabric._capsule_fs.CapsuleRequiredFileError`
    instead; only an absent stream reads as no records.
    """
    out: list[Any] = []
    if required:
        text = read_required_capsule_member(path, operation="reading model calls")
    else:
        try:
            text = read_capsule_text_or_none(
                path.parent, path.name, operation="reading model calls", errors="replace"
            )
        except OSError:
            return out
    if text is None:
        return out
    for line in split_lines(text):
        if not line.strip():
            continue
        try:
            out.append(json.loads(line))
        except (ValueError, RecursionError):
            # RecursionError: nested deeper than the decoder allows -- malformed
            # too (no capture writer nests that deep), not a crash of the reader.
            out.append(line)
    return out


def read_logical_model_calls(path: Path, *, required: bool = False) -> list[dict[str, Any]]:
    """Logical model-call records of a ``model-calls.jsonl`` (malformed lines skipped).

    *required*: see :func:`_read_lines`.
    """
    return [
        r for r in logical_model_calls(_read_lines(path, required=required))
        if isinstance(r, dict)
    ]


def count_logical_model_calls_in_file(path: Path, *, required: bool = False) -> int:
    """``model_call_count`` for a ``model-calls.jsonl``.

    A malformed non-blank line still counts as one call (the pre-ADR-0305
    line count did), so the count never drops evidence it cannot parse.
    Missing file -> 0. *required*: see :func:`_read_lines`.
    """
    return count_logical_model_calls(_read_lines(path, required=required))


def count_unpaired_model_calls_in_file(path: Path, *, required: bool = False) -> int:
    """``model_call_count`` as a version that did not pair proxy records stated it.

    Up to v0.129.0 a call that ``nova api-proxy`` and its captured client both
    recorded counted twice. A reader that holds a manifest's figure against the
    file must not take that difference for lost calls. *required*: see
    :func:`_read_lines`.
    """
    records = _read_lines(path, required=required)
    return sum(role.counts for role in classify_model_calls(records, pair_proxy=False))


def split_model_calls(records: Iterable[_T]) -> tuple[list[_T], list[_T]]:
    """``(logical, transport)``: every record lands in exactly one list."""
    items = list(records)
    logical: list[_T] = []
    transport: list[_T] = []
    for r, role in zip(items, classify_model_calls(items)):
        (logical if role.counts else transport).append(r)
    return logical, transport


def non_counting_model_call_ids(path: Path) -> set[str]:
    """``model_call_id`` of every record in ``path`` that is not a model call.

    For line-by-line consumers (knowledge-graph ingest) that cannot hold the
    whole file in their own loop: skip a parsed record whose id is in the set.
    """
    items = _read_lines(path)
    out: set[str] = set()
    for r, role in zip(items, classify_model_calls(items)):
        if not role.counts and isinstance(r, Mapping):
            cid = r.get("model_call_id")
            if isinstance(cid, str):
                out.add(cid)
    return out
