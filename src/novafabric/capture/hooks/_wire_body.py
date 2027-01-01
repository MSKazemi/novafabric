"""Generic wire-level response recording for registry model hosts (ADR-0324, experimental).

The wire hooks (``httpx``/``httpx2``, ``requests``) record the **response** of an HTTP
call to a registry model host, not only its request, when:

* the call is a *logical* model call under ADR-0305 -- no SDK call scope is open (an
  OpenAI/Anthropic SDK call is recorded, and served, by its SDK hook); and
* no dedicated server claims it (Ollama ``/api/chat``/``/api/generate``, ADR-0320; AWS
  Bedrock ``Converse``/``ConverseStream``, ADR-0323); and
* recording is not switched off (``NOVAFABRIC_CAPTURE_WIRE_RESPONSES=off``).

Such a record carries ``io.novafabric.api_surface: "generic-wire"`` (its replay queue),
``io.novafabric.wire.request`` (the match key: method, path and a digest of the canonical
query and body -- never the body itself) and, when the body was recorded,
``io.novafabric.wire.response`` (status, allowlisted headers, the body as UTF-8 text
chunks in read order). When it was not, ``io.novafabric.response_not_recorded`` says
why and mocked replay refuses the record (ADR-0319).

Bodies are stored as decoded text so the finalize-time secret scanner redacts them like
every other value (ADR-0009). Pure helpers and a byte sink only; no import-time IO.
"""

from __future__ import annotations

import codecs
import hashlib
import json
import zlib
from collections.abc import Collection, Iterable, Iterator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from novafabric.capture._url_params import (
    CREDENTIAL_PARAMS,
    NESTED_CREDENTIAL_PARAMS,
    innermost_name,
)
from novafabric.capture.hooks._ollama import RESPONSE_NOT_RECORDED_EXT
from novafabric.capture.hooks._sdk_streams import (
    API_SURFACE_EXT,
    MAX_FOLDED_CHARS,
    ResponseNotRead,
)
from novafabric.capture.hooks._wire_usage import apply_usage, note_reply_error
from novafabric.capture.run_settings import WIRE_RESPONSES_ENV, run_settings

#: ``API_SURFACE_EXT`` value -- and replay queue -- of a generic wire record.
GENERIC_WIRE_SURFACE = "generic-wire"
#: Reverse-DNS extension keys (additive, optional).
WIRE_REQUEST_EXT = "io.novafabric.wire.request"
WIRE_RESPONSE_EXT = "io.novafabric.wire.response"
#: Reverse-DNS extension key (additive, optional): the SDK method a wire call was made
#: through, when mocked replay refuses that method and so never serves the record.
UNSERVED_SURFACE_EXT = "io.novafabric.unserved_sdk_surface"
#: Reverse-DNS extension key: ``true`` on a wire record whose response body raised
#: part-way. Replay reads it so that such a record takes no SDK queue position.
STREAM_FAILED_EXT = "io.novafabric.stream_failed"
#: The values capture writes there (the dispatcher's names for the refused methods,
#: and ``urllib.request``, which mocked replay does not intercept).
UNSERVED_SDK_SURFACES: frozenset[str] = frozenset(
    f"anthropic.beta.messages.{method}"
    for method in ("create", "create (async)", "stream", "stream (async)")
) | {"urllib.request"}
_unserved_surface: ContextVar[str | None] = ContextVar(
    "novafabric_unserved_sdk_surface", default=None)


@contextmanager
def unserved_sdk_call(surface: str) -> Iterator[None]:
    """Name *surface* on every generic-wire record written inside this context."""
    token = _unserved_surface.set(surface)
    try:
        yield
    finally:
        with suppress(ValueError):  # closed from another context
            _unserved_surface.reset(token)


#: Format version of ``io.novafabric.wire.response``.
WIRE_FORMAT_VERSION = 1
#: Version of the match key (``v`` of ``io.novafabric.wire.request``) new records use.
#: It names the rule for which query parameters stay out of the digest: 1 is the short
#: list :data:`CREDENTIAL_QUERY_KEYS`, 2 adds the shared list of :mod:`_url_params`,
#: flat and nested. Only that rule differs, so a query without such a parameter has the
#: same digest in both, and a NovaFabric that knows only version 1 still matches it.
WIRE_KEY_VERSION = 2
#: The versions this NovaFabric can compute. A reader uses the recording's own version.
WIRE_KEY_VERSIONS: frozenset[int] = frozenset({1, 2})

#: Caps per response (fail closed: past either, the body is dropped, never truncated).
MAX_WIRE_BODY_CHARS = MAX_FOLDED_CHARS
MAX_WIRE_CHUNKS = 65_536
#: Encodings capture inflates itself (``zlib``), with their window bits. ``br``/``zstd``
#: need a decoder of the observing library: its own decoded bytes, or a second
#: instance of its decoder (``decompressor``).
_ZLIB_WBITS: dict[str, int] = {
    "gzip": 16 + zlib.MAX_WBITS, "x-gzip": 16 + zlib.MAX_WBITS, "deflate": zlib.MAX_WBITS,
}

#: Response headers kept (exact names), and kept prefixes. Everything else -- notably
#: ``set-cookie``, ``authorization``, ``www-authenticate``, ``location``, and the framing
#: headers ``content-encoding``/``content-length``/``transfer-encoding`` -- is dropped.
RESPONSE_HEADER_ALLOWLIST: frozenset[str] = frozenset({
    "content-type", "retry-after", "retry-after-ms", "x-request-id", "request-id",
})
RESPONSE_HEADER_PREFIXES: tuple[str, ...] = ("x-ratelimit-", "ratelimit-")
#: Most headers kept per response.
MAX_WIRE_HEADERS = 64
#: Longest header value kept (characters).
MAX_WIRE_HEADER_VALUE = 1024

#: Query parameters left out of a version 1 match key. Frozen: a change here would stop
#: the capsules recorded with it from matching. New names go to :mod:`_url_params`,
#: where a changed list needs a new :data:`WIRE_KEY_VERSION` for the same reason.
CREDENTIAL_QUERY_KEYS: frozenset[str] = frozenset({
    "key", "api_key", "apikey", "api-key", "access_token", "token", "sig", "signature",
    "x-goog-api-key",
})
CREDENTIAL_QUERY_PREFIXES: tuple[str, ...] = ("x-amz-",)
#: Names a version 2 key leaves out besides those. ``code`` stays in the key: it is
#: usually a plain value (a country, a language), and dropping it would let two
#: different questions match.
_V2_CREDENTIAL_KEYS: frozenset[str] = frozenset(CREDENTIAL_PARAMS) - {"code"}
#: A ``token`` nested directly in one of these is a pagination cursor (``page[token]``).
#: It stays in a version 2 key, or one page's answer would be served for another.
_PAGINATION_NAMES: frozenset[str] = frozenset({
    "page", "next_page", "pagination", "paging", "next", "prev", "previous", "cursor",
    "continuation",
})
#: Top-level JSON request keys that change between runs: never part of the match key.
VOLATILE_BODY_KEYS: frozenset[str] = frozenset({
    "request_id", "requestId", "client_request_id", "timestamp", "nonce",
})


def recording_off_reason() -> str | None:
    """Why the current run records no wire responses, or ``None``. Fixed as it starts."""
    value = run_settings().wire_off
    if value is not None:
        return f"wire response recording is off ({WIRE_RESPONSES_ENV}={value})"
    return None


def records_body(gen_ai_system: str, *, in_sdk_call: bool, dedicated: bool) -> bool:
    """Whether a registry-matched wire call is a generic-wire call (ADR-0324 D1/D6)."""
    return bool(gen_ai_system) and gen_ai_system != "unknown" and not (in_sdk_call or dedicated)


# ── the match key ────────────────────────────────────────────────────────────


def _pagination_cursor(name: str) -> bool:
    """Whether *name* (lower case) is a ``token`` nested in a pagination name."""
    parts = [p for p in name.replace("]", "").split("[") if p and not p.isdigit()]
    return len(parts) > 1 and parts[-1] == "token" and parts[-2] in _PAGINATION_NAMES


def _credential_key(name: str, version: int) -> bool:
    lowered = name.lower()
    if lowered in CREDENTIAL_QUERY_KEYS or lowered.startswith(CREDENTIAL_QUERY_PREFIXES):
        return True
    return version >= 2 and (
        lowered in _V2_CREDENTIAL_KEYS
        or (innermost_name(lowered) in NESTED_CREDENTIAL_PARAMS
            and not _pagination_cursor(lowered))
    )


def canonical_query(query: str, version: int = WIRE_KEY_VERSION) -> list[list[str]]:
    """The query's parameters, sorted, without the credential parameters of *version*."""
    pairs = parse_qsl(query, keep_blank_values=True)
    return sorted([k, v] for k, v in pairs if not _credential_key(k, version))


def canonical_body(body: bytes | str | None) -> tuple[str, str]:
    """``(kind, canonical text)``: ``json`` (key-sorted, volatile top-level keys removed),
    ``bytes`` (hex of the raw bytes) or ``empty``."""
    if body is None or body == b"" or body == "":
        return "empty", ""
    raw = body.encode("utf-8") if isinstance(body, str) else bytes(body)
    try:
        parsed = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return "bytes", raw.hex()
    if isinstance(parsed, dict):
        parsed = {k: v for k, v in parsed.items() if k not in VOLATILE_BODY_KEYS}
    return "json", json.dumps(parsed, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def request_key(
    method: str, url: str, body: bytes | str | None, *, version: int = WIRE_KEY_VERSION,
) -> dict[str, Any]:
    """The ``io.novafabric.wire.request`` value: key version, method, path, body kind,
    digest. *version* is one of :data:`WIRE_KEY_VERSIONS`."""
    parts = urlsplit(url)
    kind, text = canonical_body(body)
    material = json.dumps(
        {"q": canonical_query(parts.query, version), "b": text},
        sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    )
    return {
        "v": version,
        "method": str(method or "").upper(),
        "path": parts.path or "/",
        "body": kind,
        "digest": "sha256:" + hashlib.sha256(material.encode("utf-8")).hexdigest(),
    }


# ── the response ─────────────────────────────────────────────────────────────


def _header_allowed(name: str) -> bool:
    return name in RESPONSE_HEADER_ALLOWLIST or name.startswith(RESPONSE_HEADER_PREFIXES)


def allowed_headers(items: Iterable[Any]) -> list[list[str]]:
    """``[[name, value], ...]`` of the allowlisted headers among *items* (pairs), names
    lower-cased, in order. Anything that is not a pair of strings is skipped."""
    out: list[list[str]] = []
    for item in items:
        try:
            name, value = item
        except (TypeError, ValueError):
            continue
        if isinstance(name, bytes):
            name = name.decode("latin-1")
        if isinstance(value, bytes):
            value = value.decode("latin-1")
        if not (isinstance(name, str) and isinstance(value, str)):
            continue
        lowered = name.strip().lower()
        if _header_allowed(lowered) and len(value) <= MAX_WIRE_HEADER_VALUE:
            out.append([lowered, value])
        if len(out) >= MAX_WIRE_HEADERS:
            break
    return out


def header_pairs(headers: Any) -> list[tuple[Any, Any]]:
    """The (name, value) pairs of an httpx / requests / urllib3 headers object. Never raises."""
    if headers is None:
        return []
    try:
        multi = getattr(headers, "multi_items", None)  # httpx: repeated headers kept
        if callable(multi):
            return list(multi())
        return list(headers.items())
    except Exception:  # noqa: BLE001 -- capture must never fail the workload
        return []


def content_encoding(headers: Any) -> str:
    try:
        value = headers.get("content-encoding", "") if headers is not None else ""
        return str(value or "").strip().lower()
    except Exception:  # noqa: BLE001
        # Unreadable headers: the body is treated as not encoded.
        return ""


class WireBodySink:
    """The body of one response, as UTF-8 text chunks in read order. Never raises.

    ``add`` takes the bytes as the workload's read returned them. ``gzip``/``deflate``
    bytes are inflated here, incrementally and bounded by the cap; a library that
    decodes itself sets ``decoded`` before each ``add`` (``library_decodes``: the
    encodings it can decode). ``decompressor`` is a fresh decoder of the observing
    library (``decode``/``flush``) for an encoding not inflated here, used on the
    copy only. The workload's own bytes are never changed.

    ``not_recorded`` is set (and the chunks dropped) on the first reason the body cannot
    be recorded faithfully: a ``content-encoding`` nobody here decodes, a compressed
    body that does not inflate cleanly, bytes that are not UTF-8, or a cap.
    """

    def __init__(
        self, *, encoding: str = "", library_decodes: Collection[str] = (),
        decompressor: Any = None, not_recorded: str | None = None,
    ) -> None:
        self.chunks: list[str] = []
        #: Set from the start when only the read's outcome is wanted, not the body.
        self.not_recorded = not_recorded
        #: Whether the next ``add`` receives bytes the library already decoded.
        self.decoded = False
        self._chars = 0
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="strict")
        self._encoding = "" if encoding == "identity" else encoding
        self._library_decodes = frozenset(library_decodes)
        #: How the compressed body is being read, fixed by the first ``add``.
        self._mode: bool | None = None
        self._inflater: Any = None
        self._decompressor = decompressor
        self._cut_short = False
        known = {*_ZLIB_WBITS, *self._library_decodes}
        if self._encoding and self._encoding not in known and decompressor is None:
            self._drop(f"the body was read with content-encoding {encoding!r}, "
                       "which capture does not decode")

    def _drop(self, why: str) -> None:
        if self.not_recorded is None:
            self.not_recorded = why
        self.chunks = []

    def add(self, data: Any) -> None:
        if self.not_recorded is not None or not data:
            return
        try:
            raw = bytes(data)
            if self._encoding:
                inflated = self._inflate(raw)
                if inflated is None:
                    return
                raw = inflated
            text = self._decoder.decode(raw)
        except UnicodeDecodeError:
            self._drop("the response body is not UTF-8 text")
            return
        except Exception:  # noqa: BLE001 -- an odd chunk type loses the body, never the call
            self._drop("the response body could not be copied")
            return
        self._append(text)

    def _inflate(self, data: bytes) -> bytes | None:
        """The identity bytes of one read of a compressed body, or ``None`` (dropped)."""
        if self._mode is None:
            self._mode = self.decoded
        if self._mode != self.decoded:
            self._drop("the response body was read both decoded and compressed")
        elif self.decoded:
            if self._encoding in self._library_decodes:
                return data
        elif self._encoding in _ZLIB_WBITS:
            return self._zlib(data)
        elif self._decompressor is not None:
            return self._library(data)
        self._drop(f"content-encoding {self._encoding!r} is not decoded by capture")
        return None

    def _zlib(self, data: bytes) -> bytes | None:
        first = self._inflater is None
        if first:
            self._inflater = zlib.decompressobj(_ZLIB_WBITS[self._encoding])
        try:
            try:
                out: bytes = self._inflater.decompress(data, MAX_WIRE_BODY_CHARS + 1)
            except zlib.error:
                if not (first and self._encoding == "deflate"):
                    raise
                # Some servers send raw deflate under that name; httpx accepts both.
                self._inflater = zlib.decompressobj(-zlib.MAX_WBITS)
                out = self._inflater.decompress(data, MAX_WIRE_BODY_CHARS + 1)
        except zlib.error:
            self._drop(f"the {self._encoding} response body could not be decompressed")
            return None
        if self._inflater.unconsumed_tail:
            self._drop(f"the response body exceeds the {MAX_WIRE_BODY_CHARS}-character cap")
            return None
        if self._inflater.unused_data:
            self._drop(f"the response body holds data after its {self._encoding} stream")
            return None
        return out

    def _library(self, data: bytes) -> bytes | None:
        """One read through the library's decoder (``bytes``, or an iterator of
        them in ``httpx2``), or ``None`` (dropped)."""
        out = bytearray()
        try:
            decoded = self._decompressor.decode(data)
            for piece in (decoded,) if isinstance(decoded, bytes) else decoded:
                out += piece
                if len(out) > MAX_WIRE_BODY_CHARS:
                    self._drop(
                        f"the response body exceeds the {MAX_WIRE_BODY_CHARS}-character cap")
                    return None
        except Exception:  # noqa: BLE001 -- the library's own error types
            self._drop(f"the {self._encoding} response body could not be decompressed")
            return None
        return bytes(out)

    @property
    def truncated(self) -> bool:
        """The compressed bytes read so far stop inside the compressed stream."""
        if self._inflater is not None:
            return not self._inflater.eof
        return self._cut_short

    def _check_library_end(self) -> None:
        """Whether the library's decoder saw the end of its stream: ``brotli`` is
        asked directly, the others raise from ``flush``."""
        if self._decompressor is None or self._mode is not False:
            return
        try:
            finished = getattr(
                getattr(self._decompressor, "decompressor", None), "is_finished", None)
            if callable(finished) and not finished():
                self._cut_short = True
            for _ in self._decompressor.flush():  # nothing is left to emit
                pass
        except Exception:  # noqa: BLE001
            # The decompressor state is unknown: the body is marked as cut short.
            self._cut_short = True

    def _append(self, text: str) -> None:
        if not text:
            return
        self._chars += len(text)
        if self._chars > MAX_WIRE_BODY_CHARS:
            self._drop(f"the response body exceeds the {MAX_WIRE_BODY_CHARS}-character cap")
        elif len(self.chunks) >= MAX_WIRE_CHUNKS:
            self._drop(f"the response body exceeds the {MAX_WIRE_CHUNKS}-chunk cap")
        else:
            self.chunks.append(text)

    def close(self) -> None:
        """Flush the decoder: a body that ends inside a multi-byte character is not text."""
        if self.not_recorded is not None:
            return
        self._check_library_end()
        try:
            self._append(self._decoder.decode(b"", final=True))
        except UnicodeDecodeError:
            self._drop("the response body is not UTF-8 text")

    # ``_StreamState`` accumulator protocol (``add`` above, ``response`` here).
    def response(self) -> WireBodySink:
        return self


#: ``response_not_recorded`` of a response still unread when its capture ended.
BODY_NOT_READ = "the response body was not read to its end before capture ended"


def read_failure_reason(error: BaseException | None) -> str | None:
    """Why *error*, how a body's read ended, leaves no response to record."""
    if error is None:
        return None
    if isinstance(error, ResponseNotRead):
        return BODY_NOT_READ
    return f"the response stream failed part-way ({type(error).__name__})"


def mark_read_error(record: dict[str, Any], error: BaseException) -> None:
    """Mark *record* for a body read that did not end.

    It raised part-way: the call failed, whatever its HTTP status. The exception's
    text is left out: it can quote body bytes. Or capture ended first
    (:class:`ResponseNotRead`): ``partial``, neither a success nor a failed call. A
    workload that stops reading early and closes the response gets neither.
    """
    if isinstance(error, ResponseNotRead):
        if record.get("status") == "success":
            record["status"] = "partial"
        record.setdefault("extensions", {})[RESPONSE_NOT_RECORDED_EXT] = BODY_NOT_READ
        return
    kind = type(error).__name__
    record["status"] = "error"
    record["error"] = {
        "type": kind,
        "message": f"the response stream failed part-way ({kind})",
        "traceback_ref": None,
    }
    record.setdefault("extensions", {})[STREAM_FAILED_EXT] = True


def mark_generic(record: dict[str, Any], method: str, url: str, body: bytes | str | None) -> None:
    """Mark *record* a generic-wire call and attach its match key. Never raises."""
    try:
        ext = record.setdefault("extensions", {})
        ext[API_SURFACE_EXT] = GENERIC_WIRE_SURFACE
        ext[WIRE_REQUEST_EXT] = request_key(method, url, body)
        surface = _unserved_surface.get()
        if surface is not None:
            ext[UNSERVED_SURFACE_EXT] = surface
    except Exception:  # noqa: BLE001 -- capture must never fail the workload
        pass


def apply_response(
    record: dict[str, Any], *, status: int, reason: str, headers: Any,
    sink: WireBodySink | None, streamed: bool, complete: bool,
    not_recorded: str | None = None,
) -> None:
    """Attach the recorded response -- or why there is none -- to a generic-wire record."""
    ext = record.setdefault("extensions", {})
    off = recording_off_reason()
    if sink is not None:
        sink.close()
    why = (
        off or not_recorded
        or (sink.not_recorded if sink is not None else "the response body was not read")
    )
    if why is None and complete and sink is not None and sink.truncated:
        why = "the compressed response body ended early"
    if why is None and not 100 <= status <= 599:
        why = "no HTTP response was received"
    if why is not None:
        ext[RESPONSE_NOT_RECORDED_EXT] = why
        return
    assert sink is not None
    ext[WIRE_RESPONSE_EXT] = {
        "v": WIRE_FORMAT_VERSION,
        "status": status,
        "reason": reason if isinstance(reason, str) else "",
        "headers": allowed_headers(header_pairs(headers)),
        "streamed": streamed,
        "complete": complete,
        "bytes": sum(len(c.encode("utf-8")) for c in sink.chunks),
        "chunks": list(sink.chunks),
    }
    if status < 400:
        apply_usage(record, sink.chunks)
    if 200 <= status < 300:
        note_reply_error(record, sink.chunks, status=status)


def has_wire_response(record: Any) -> bool:
    """A generic-wire record that holds a recorded response (structure only; the replay
    side validates every field again before serving it)."""
    if not isinstance(record, dict):
        return False
    ext = record.get("extensions")
    if not isinstance(ext, dict) or ext.get(API_SURFACE_EXT) != GENERIC_WIRE_SURFACE:
        return False
    response = ext.get(WIRE_RESPONSE_EXT)
    return (
        isinstance(response, dict)
        and isinstance(response.get("chunks"), list)
        and isinstance(ext.get(WIRE_REQUEST_EXT), dict)
    )
