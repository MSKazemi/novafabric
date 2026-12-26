"""httpx / httpx2 capture hooks (wire-level layer).

Wraps ``Client.send`` (sync) and ``AsyncClient.send`` (async) and records
every request whose URL is matched by the active URL registry (see
:mod:`._url_registry`): one ``model-calls.jsonl`` record per HTTP attempt and
one ``network_events.jsonl`` event. A redirect the client follows to another scheme,
host or port adds a network event per such hop (:mod:`._hops`).

Two client libraries share this code:

* :class:`HttpxHook` patches ``httpx`` -- the client under the ``anthropic``
  SDK, ``openai`` < 3, and most other Python LLM clients;
* :class:`Httpx2Hook` patches ``httpx2`` -- the client ``openai`` 3.x builds
  by default (``openai.OpenAI()`` -> ``SyncHttpxClientWrapper``, whose MRO
  resolves to ``httpx2.Client``, not ``httpx.Client``). Without it an OpenAI
  call left no transport record and no network event at all.

``httpx2`` is never a dependency: :class:`Httpx2Hook` is installed only when
it is importable, and is a no-op otherwise.

Under an SDK call (``record_roles.sdk_call_scope``) the record is stamped
``transport`` of that logical call (ADR-0305), so an SDK call is still counted
once whichever client library carried it.

Wire-level capture is the primary growth axis per RFC-0001 Option C.
The async path is required for LLM SDKs that use ``AsyncClient``
(e.g. ``langchain_ollama`` when invoked via ``ainvoke`` / ``asyncio.run``).

Recording is fail-open (:mod:`._fail_open`): the response or the transport's
exception passes through unchanged even when building or writing the record
fails.

Ollama ``/api/chat`` and ``/api/generate`` (ADR-0320, experimental): the
response is recorded too (:mod:`._ollama`). A buffered body (``send(stream=False)``,
e.g. ``client.post``) is parsed at ``send``. A streamed body (``client.stream``,
``send(stream=True)``; what the ``ollama`` SDK does for ``stream=True`` and
``langchain_ollama`` always) is never read by the hook: ``response.stream`` is
wrapped so the chunks are copied as the workload reads them, and the record is
written once, when that read ends -- exhausted, closed, or garbage-collected; a
stream closed before Ollama's ``done`` object is recorded as delivered and
flagged ``io.novafabric.stream_complete: false``.
"""
from __future__ import annotations

import functools
import importlib
import json
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, ClassVar
from urllib.parse import urlparse

from novafabric.capture._ulid import new_ulid
from novafabric.capture.event_recorder import _is_ai_api, get_current_recorder, get_current_writer
from novafabric.capture.hooks._fail_open import (
    MODEL_CALLS_STREAM,
    exception_text,
    fail_open,
    note_capture_failure,
)
from novafabric.capture.hooks._hops import HopTrail, record_hop_events
from novafabric.capture.hooks._layering import claim_request
from novafabric.capture.hooks._lifecycle import MODEL_CALLS, abandonment_safe, begin_call
from novafabric.capture.hooks._ollama import (
    NdjsonSplitter,
    OllamaAccumulator,
    apply_response,
    ollama_surface,
    operation_name,
    request_body,
    request_streams,
)
from novafabric.capture.hooks._otel_genai import (
    build_record_envelope,
    extract_request_attributes,
    safe_response_size,
)
from novafabric.capture.hooks._sdk_streams import (
    CaptureBinding,
    ResponseNotRead,
    _StreamState,
)
from novafabric.capture.hooks._unlisted_host import (
    UnlistedCall,
    answering,
    note_unlisted_model_call,
)
from novafabric.capture.hooks._url_registry import (
    UrlRegistry,
    load_url_registry,
)
from novafabric.capture.hooks._wire_body import (
    BODY_NOT_READ,
    WireBodySink,
    content_encoding,
    mark_generic,
    mark_read_error,
    read_failure_reason,
    recording_off_reason,
    records_body,
)
from novafabric.capture.hooks._wire_body import apply_response as apply_wire_response
from novafabric.capture.record_roles import current_sdk_call_id, stamp_wire_record

if TYPE_CHECKING:
    from novafabric.capture.capsule import CapsuleWriter

NETWORK_EVENTS_STREAM = "network_events.jsonl"

@dataclass
class _Send:
    """The httpx-family send being recorded in this context."""

    request: Any
    #: Its redirect hops; ``None`` inside a nested send, whose hops are not its own.
    trail: HopTrail | None
    #: Redirect requests the client has built for it and not yet sent.
    redirects: list[Any] = field(default_factory=list)


#: Set while an httpx-family send is being recorded in this context. A nested
#: send -- ``httpx2.Client`` subclassing or delegating to a patched
#: ``httpx.Client``, or both hooks patching one inherited ``send`` -- passes
#: through unrecorded, so one HTTP attempt is never recorded twice.
_recording_send: ContextVar[_Send | None] = ContextVar(
    "novafabric_httpx_recording_send", default=None
)


@contextmanager
def _owning_send(request: Any, trail: HopTrail) -> Iterator[None]:
    """Own one send: a nested httpx-family send passes through unrecorded, and so
    does the one ``aiohttp`` request the transport makes for it (``httpx_aiohttp``,
    behind ``openai.DefaultAioHttpClient``). Other requests made during the send
    (event hooks, auth flows) are still recorded by their own hooks."""
    token = _recording_send.set(_Send(request, trail))
    try:
        with claim_request(str(request.url)):
            yield
    finally:
        with suppress(ValueError):  # closed from another context
            _recording_send.reset(token)


#: The unlisted-host request being sent in this context, already judged: a second
#: patched ``send`` it is passed on to must not count it again.
_judged_request: ContextVar[Any] = ContextVar("novafabric_httpx_judged_request", default=None)


@contextmanager
def _unrecorded(library: str, request: Any) -> Iterator[UnlistedCall]:
    """Around a send that is not recorded: count it when it is a model call to a host
    the registry does not list. The caller puts the response in ``answer``. The claim
    keeps ``aiohttp`` below (``httpx_aiohttp``) from counting the same request."""
    counted: UnlistedCall | None = None
    if _recording_send.get() is None and _judged_request.get() is not request:
        with fail_open(library, MODEL_CALLS_STREAM):
            counted = note_unlisted_model_call(
                library, request.method, str(request.url), lambda: _sent_content(request)
            )
    if counted is None:
        with _passing_through(request), answering(None) as sent:
            yield sent
        return
    token = _judged_request.set(request)
    try:
        with claim_request(str(request.url)), answering(counted) as sent:
            yield sent
    finally:
        with suppress(ValueError):  # closed from another context
            _judged_request.reset(token)


@contextmanager
def _passing_through(request: Any) -> Iterator[None]:
    """Around a send that is not recorded: one made during a recorded send (by an
    event hook, say) must not put its redirects on that send's trail. The same
    request passed on by a second patched ``send`` keeps it."""
    current = _recording_send.get()
    if current is None or current.request is request:
        yield
        return
    token = _recording_send.set(_Send(current.request, None))
    try:
        yield
    finally:
        with suppress(ValueError):  # closed from another context
            _recording_send.reset(token)


def _note_redirect(request: Any) -> None:
    send = _recording_send.get()
    if send is not None and send.trail is not None:
        send.redirects.append(request)


def _open_hop(library: str, request: Any) -> HopTrail | None:
    """The trail, with a hop opened, when *request* is a redirect being followed."""
    send = _recording_send.get()
    if send is None or send.trail is None:
        return None
    for index, redirect in enumerate(send.redirects):
        if redirect is request:
            del send.redirects[index]
            with fail_open(library, NETWORK_EVENTS_STREAM):
                send.trail.open(str(request.method), str(request.url))
            return send.trail
    return None


def _close_hop(trail: HopTrail, response: Any) -> None:
    if response is None:
        trail.close(599)
    else:
        trail.close(getattr(response, "status_code", None), safe_response_size(response))


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class HttpxHook:
    """Records registry-matched requests sent through ``httpx`` clients."""

    #: The client library this hook patches (``Client``/``AsyncClient`` in it).
    module_name: ClassVar[str] = "httpx"
    #: ``NetworkEvent.library`` and the hook name in fail-open warnings.
    library: ClassVar[str] = "httpx"

    def __init__(
        self,
        writer: "CapsuleWriter",
        parent_span_id: str,
        *,
        registry: UrlRegistry | None = None,
    ) -> None:
        self._writer = writer
        self._parent_span_id = parent_span_id
        self._registry = registry if registry is not None else load_url_registry()
        self._original_sync: Any = None
        self._original_async: Any = None
        #: (class, attribute, original, whether the class defined it itself).
        self._patched: list[tuple[Any, str, Any, bool]] = []
        #: The patched client module (its byte-stream base classes are needed
        #: to wrap a streamed Ollama body) and the wrapper classes built for it.
        self._module: Any = None
        self._tee_types: tuple[type, type] | None = None
        #: Set by :meth:`uninstall` (see ``CaptureBinding``).
        self._torn_down = False

    def install(self) -> None:
        try:
            module = importlib.import_module(self.module_name)
            sync_cls = module.Client
            async_cls = module.AsyncClient
            original_sync = sync_cls.send
            original_async = async_cls.send
        except (ImportError, AttributeError):
            return
        hook_self = self
        self._module = module
        self._torn_down = False
        self._original_sync = original_sync
        self._original_async = original_async

        # ── sync path ────────────────────────────────────────────────────
        @functools.wraps(original_sync)
        def patched_send(client_self: Any, request: Any, **kwargs: Any) -> Any:
            original_bound = original_sync.__get__(client_self, type(client_self))
            return hook_self._wrapped_send(request, original=original_bound, **kwargs)

        # ── async path ───────────────────────────────────────────────────
        @functools.wraps(original_async)
        async def patched_async_send(client_self: Any, request: Any, **kwargs: Any) -> Any:
            original_bound = original_async.__get__(client_self, type(client_self))
            return await hook_self._wrapped_send_async(
                request, original=original_bound, **kwargs
            )

        self._patch(sync_cls, "send", patched_send)
        self._patch(async_cls, "send", patched_async_send)
        self._patch_redirects(sync_cls, async_cls)

    def _patch(self, cls: Any, attr: str, replacement: Any) -> None:
        self._patched.append((cls, attr, getattr(cls, attr), attr in vars(cls)))
        setattr(cls, attr, replacement)

    def _patch_redirects(self, sync_cls: Any, async_cls: Any) -> None:
        """See each redirect the client follows inside ``send``. These are private
        methods: without them the call is recorded and its redirects are not."""
        build_sync = getattr(sync_cls, "_build_redirect_request", None)
        build_async = getattr(async_cls, "_build_redirect_request", None)
        single_sync = getattr(sync_cls, "_send_single_request", None)
        single_async = getattr(async_cls, "_send_single_request", None)
        if None in (build_sync, build_async, single_sync, single_async):
            return
        library = self.library

        def noting(original: Any) -> Any:
            @functools.wraps(original)
            def build(client_self: Any, request: Any, response: Any) -> Any:
                redirect = original(client_self, request, response)
                _note_redirect(redirect)
                return redirect

            return build

        @functools.wraps(single_sync)  # type: ignore[arg-type]
        def send_single(client_self: Any, request: Any) -> Any:
            trail = _open_hop(library, request)
            if trail is None:
                return single_sync(client_self, request)  # type: ignore[misc]
            response: Any = None
            try:
                response = single_sync(client_self, request)  # type: ignore[misc]
                return response
            finally:
                _close_hop(trail, response)

        @functools.wraps(single_async)  # type: ignore[arg-type]
        async def send_single_async(client_self: Any, request: Any) -> Any:
            trail = _open_hop(library, request)
            if trail is None:
                return await single_async(client_self, request)  # type: ignore[misc]
            response: Any = None
            try:
                response = await single_async(client_self, request)  # type: ignore[misc]
                return response
            finally:
                _close_hop(trail, response)

        self._patch(sync_cls, "_build_redirect_request", noting(build_sync))
        self._patch(async_cls, "_build_redirect_request", noting(build_async))
        self._patch(sync_cls, "_send_single_request", send_single)
        self._patch(async_cls, "_send_single_request", send_single_async)

    def is_live(self) -> bool:
        """False once :meth:`uninstall` has run (see ``CaptureBinding``)."""
        return not self._torn_down

    def uninstall(self) -> None:
        self._torn_down = True
        while self._patched:
            cls, attr, original, owned = self._patched.pop()
            try:
                if owned:
                    setattr(cls, attr, original)
                else:
                    # The class inherited it: drop our override rather than
                    # pin a copy of whatever the base class held at install time.
                    delattr(cls, attr)
            except (AttributeError, TypeError):
                pass
        self._original_sync = None
        self._original_async = None

    @staticmethod
    def _status_code(response: Any, error_status: int | None) -> int:
        if error_status is not None:
            return error_status
        if response is None:
            return 0
        status = getattr(response, "status_code", 200)
        return status if isinstance(status, int) else 200

    def _record(
        self,
        request: Any,
        response: Any,
        started: str,
        duration_ms: int,
        error_status: int | None,
        error: BaseException | None = None,
        t0: float | None = None,
    ) -> None:
        """Write the model-call record and the network event. Never raises.

        An Ollama ``/api/chat`` / ``/api/generate`` response whose body is still
        unread gets its model-call record when the workload's read ends
        (:meth:`_defer_ollama_record`); the network event is written now.
        """
        url = ""
        status_code = 0
        with fail_open(self.library, MODEL_CALLS_STREAM):
            url = str(request.url)
            status_code = self._status_code(response, error_status)
            if self._generic_wire(url):
                if not self._defer_wire_record(
                    request, response, url, status_code, started, t0
                ):
                    self._write_wire_call(
                        request, url, status_code, started, duration_ms,
                        response=response, error=error,
                    )
            elif not self._defer_ollama_record(
                request, response, url, status_code, started, t0
            ):
                self._write_model_call(
                    request, url, status_code, started, duration_ms,
                    response=response, error=error,
                )
        if not url:
            return
        with fail_open(self.library, NETWORK_EVENTS_STREAM):
            self._write_network_event(request, response, url, status_code, duration_ms)

    @staticmethod
    def _request_body(request: Any) -> dict[str, Any]:
        try:
            body: Any = json.loads(_sent_content(request) or b"{}")
        except Exception:  # noqa: BLE001 -- a non-JSON body records no attributes
            body = {}
        return body if isinstance(body, dict) else {}

    def _ollama_surface(self, url: str) -> str | None:
        return ollama_surface(url, self._registry.gen_ai_system(url))

    def _write_model_call(
        self, request: Any, url: str, status_code: int, started: str, duration_ms: int,
        *, response: Any = None, error: BaseException | None = None,
        streamed_result: tuple[OllamaAccumulator, int, int | None, bool] | None = None,
        stream_error: BaseException | None = None,
        not_recorded: str | None = None,
        body: dict[str, Any] | None = None,
    ) -> None:
        if body is None:
            body = self._request_body(request)
        surface = self._ollama_surface(url)
        record = build_record_envelope(
            model_call_id=new_ulid(),
            parent_span_id=self._parent_span_id,
            started_at=started,
            finished_at=_now(),
            duration_ms=duration_ms,
            status="success" if 0 < status_code < 300 else "error",
        )
        if surface is None:
            record.update(extract_request_attributes(
                body, url=url, gen_ai_system=self._registry.gen_ai_system(url),
            ))
        else:
            record.update(extract_request_attributes(
                request_body(body, surface), url=url, gen_ai_system="ollama",
                operation_name=operation_name(surface),
            ))
            unread = isinstance(stream_error, ResponseNotRead)
            self._apply_ollama(
                record, surface, body, status_code, response, error, streamed_result,
                None if unread else stream_error, BODY_NOT_READ if unread else not_recorded,
            )
        # ``_apply_ollama`` says nothing of a failure when it could not parse the
        # body, which a stream cut inside a line cannot be.
        if stream_error is not None and record["status"] != "error":
            mark_read_error(record, stream_error)
        get_current_writer(self._writer).append_model_call(stamp_wire_record(record))

    @staticmethod
    def _apply_ollama(
        record: dict[str, Any], surface: str, body: dict[str, Any],
        status_code: int, response: Any, error: BaseException | None,
        streamed_result: tuple[OllamaAccumulator, int, int | None, bool] | None,
        stream_error: BaseException | None, not_recorded: str | None,
    ) -> None:
        """The response side of an Ollama record (ADR-0320)."""
        streamed = request_streams(body)
        if streamed_result is not None:
            acc, count, first_ms, complete = streamed_result
            apply_response(record, acc, streamed=streamed, chunk_count=count,
                           first_ms=first_ms, error=stream_error, not_recorded=not_recorded,
                           complete=complete)
            return
        acc = OllamaAccumulator(surface)
        if error is not None or not 0 < status_code < 300:
            # No response to record. The error block makes the record hold its
            # queue position, so mocked replay refuses it in order instead of
            # serving the next call's answer to it.
            why = ("the request raised before a response" if error is not None
                   else f"HTTP status {status_code}")
            apply_response(record, acc, streamed=False, chunk_count=0, first_ms=None,
                           not_recorded=why)
            record["error"] = {
                "type": type(error).__name__ if error is not None else "HTTPStatusError",
                "message": exception_text(error) if error is not None else f"HTTP {status_code}",
                "traceback_ref": None,
            }
            return
        content = _buffered_content(response)
        if content is None:
            apply_response(record, acc, streamed=False, chunk_count=0, first_ms=None,
                           not_recorded="the response body was not read")
            return
        splitter = NdjsonSplitter()
        for obj in [*splitter.feed(content), *splitter.flush()]:
            acc.add(obj)
        if splitter.failed is not None:
            apply_response(record, acc, streamed=False, chunk_count=0, first_ms=None,
                           not_recorded=splitter.failed)
            return
        if streamed:
            acc.signature.feed_lines(content)
        apply_response(record, acc, streamed=streamed, chunk_count=acc.objects,
                       first_ms=None)

    def _defer_ollama_record(
        self, request: Any, response: Any, url: str, status_code: int,
        started: str, t0: float | None,
    ) -> bool:
        """Wrap an unread Ollama response body so it is recorded when read.

        True when the model-call record is now deferred to the end of the
        workload's read; False to record now (not Ollama, an error status, a
        body already buffered, or no wrappable stream).
        """
        if response is None or not 0 < status_code < 300:
            return False
        surface = self._ollama_surface(url)
        if surface is None or _buffered_content(response) is not None:
            return False
        tee_types = self._stream_wrappers()
        if tee_types is None:
            return False
        sync_tee, async_tee = tee_types
        inner = getattr(response, "stream", None)
        if isinstance(inner, (sync_tee, async_tee)):
            return False
        if isinstance(inner, self._module.SyncByteStream):
            tee_cls = sync_tee
        elif isinstance(inner, self._module.AsyncByteStream):
            tee_cls = async_tee
        else:
            return False
        body = self._request_body(request)
        headers = getattr(response, "headers", None) or {}
        encoding = str(headers.get("content-encoding", "") or "").strip().lower()
        start_t = t0 if t0 is not None else time.monotonic()
        acc = OllamaAccumulator(surface)
        sink_box: list[_OllamaSink] = []

        def done(
            folded: Any, count: int, first_ms: int | None, complete: bool,
            error: BaseException | None = None,
        ) -> None:
            with fail_open(self.library, MODEL_CALLS_STREAM):
                self._write_model_call(
                    request, url, status_code, started,
                    int((time.monotonic() - start_t) * 1000),
                    streamed_result=(acc, count, first_ms, complete), stream_error=error,
                    not_recorded=sink_box[0].not_recorded, body=body,
                )

        state = _StreamState(acc, done, CaptureBinding.capture(self.is_live), owed=True)
        sink = _OllamaSink(state, acc, encoding)
        sink_box.append(sink)
        response.stream = tee_cls(inner, sink)
        return True

    # ── generic wire calls (ADR-0324) ────────────────────────────────────

    def _generic_wire(self, url: str) -> bool:
        """A logical call to a registry model host that no dedicated server claims."""
        return records_body(
            self._registry.gen_ai_system(url),
            in_sdk_call=current_sdk_call_id() is not None,
            dedicated=self._ollama_surface(url) is not None,
        )

    def _write_wire_call(
        self, request: Any, url: str, status_code: int, started: str, duration_ms: int,
        *, response: Any = None, error: BaseException | None = None,
        sink: WireBodySink | None = None, streamed: bool = False, complete: bool = True,
        not_recorded: str | None = None, stream_error: BaseException | None = None,
    ) -> None:
        record = build_record_envelope(
            model_call_id=new_ulid(),
            parent_span_id=self._parent_span_id,
            started_at=started,
            finished_at=_now(),
            duration_ms=duration_ms,
            status="success" if 0 < status_code < 300 else "error",
        )
        record.update(extract_request_attributes(
            self._request_body(request), url=url,
            gen_ai_system=self._registry.gen_ai_system(url),
        ))
        content = _sent_content(request)
        mark_generic(record, str(getattr(request, "method", "") or ""), url, content)
        if content is None:
            # Without its bytes the request has no match key, so no response of
            # it may be served: record the call and say why.
            not_recorded = "the request body cannot be read without consuming it"
        if sink is None and not_recorded is None:
            if error is not None or response is None:
                not_recorded = "the request raised before a response"
            else:
                content = _buffered_content(response)
                if content is None:
                    not_recorded = "the response body was not read"
                else:
                    sink = WireBodySink()
                    sink.add(content)
        apply_wire_response(
            record, status=status_code,
            reason=str(getattr(response, "reason_phrase", "") or ""),
            headers=getattr(response, "headers", None), sink=sink, streamed=streamed,
            complete=complete, not_recorded=not_recorded,
        )
        if stream_error is not None:
            mark_read_error(record, stream_error)
        get_current_writer(self._writer).append_model_call(stamp_wire_record(record))

    def _defer_wire_record(
        self, request: Any, response: Any, url: str, status_code: int,
        started: str, t0: float | None,
    ) -> bool:
        """Watch an unread generic-wire body as the workload reads it; record at the end.

        True when the record is now deferred; False to record now (no response, a body
        already read, or no wrappable stream). A body that is not kept (recording off,
        a content encoding capture does not decode) is watched all the same: the read
        can still fail."""
        if response is None or status_code == 0:
            return False
        if _buffered_content(response) is not None:
            return False
        tee_types = self._stream_wrappers()
        if tee_types is None:
            return False
        sync_tee, async_tee = tee_types
        inner = getattr(response, "stream", None)
        if isinstance(inner, (sync_tee, async_tee)):
            return False
        if isinstance(inner, self._module.SyncByteStream):
            tee_cls = sync_tee
        elif isinstance(inner, self._module.AsyncByteStream):
            tee_cls = async_tee
        else:
            return False
        encoding = content_encoding(getattr(response, "headers", None))
        body = WireBodySink(
            encoding=encoding, decompressor=self._library_decompressor(encoding),
            not_recorded=recording_off_reason())
        start_t = t0 if t0 is not None else time.monotonic()

        def done(
            sink: WireBodySink, _count: int, _first_ms: int | None, complete: bool,
            error: BaseException | None = None,
        ) -> None:
            with fail_open(self.library, MODEL_CALLS_STREAM):
                self._write_wire_call(
                    request, url, status_code, started,
                    int((time.monotonic() - start_t) * 1000), response=response,
                    sink=sink, streamed=True, complete=complete,
                    not_recorded=read_failure_reason(error),
                    stream_error=error,
                )

        state = _StreamState(body, done, CaptureBinding.capture(self.is_live), owed=True)
        response.stream = tee_cls(inner, _WireTeeSink(state))
        return True

    def _library_decompressor(self, encoding: str) -> Any:
        """A decoder of the patched client's own for ``br``/``zstd`` (``gzip`` and
        ``deflate`` are inflated by the sink), or ``None``."""
        if encoding not in ("br", "zstd"):
            return None
        try:
            decoders = importlib.import_module(f"{self.module_name}._decoders")
            return decoders.SUPPORTED_DECODERS[encoding]()
        except Exception:  # noqa: BLE001 -- not installed: the body is not recorded
            return None

    def _stream_wrappers(self) -> tuple[type, type] | None:
        if self._tee_types is None and self._module is not None:
            self._tee_types = _make_stream_wrappers(self._module)
        return self._tee_types

    def _write_network_event(
        self, request: Any, response: Any, url: str, status_code: int, duration_ms: int,
    ) -> None:
        recorder = get_current_recorder()
        if recorder is None:
            return
        parsed = urlparse(url)
        recorder.record_network_event(
            method=getattr(request, "method", "UNKNOWN") or "UNKNOWN",
            url=url,
            host=parsed.hostname or "",
            port=parsed.port,
            status_code=status_code if status_code != 0 else None,
            response_size_bytes=safe_response_size(response),
            duration_ms=float(duration_ms),
            library=self.library,
            is_ai_api=_is_ai_api(url),
        )

    def _should_record(self, request: Any) -> bool:
        """False for a nested send or an unregistered URL. Never raises."""
        if _recording_send.get() is not None:
            return False
        try:
            return self._registry.is_known(str(request.url))
        except Exception as exc:  # noqa: BLE001 -- capture must never block the workload
            note_capture_failure(self.library, MODEL_CALLS_STREAM, exc)
            return False

    def _wrapped_send(self, request: Any, original: Any = None, **kwargs: Any) -> Any:
        if original is None:
            raise RuntimeError("original send function required")
        if not self._should_record(request):
            with _unrecorded(self.library, request) as sent:
                sent.answer = original(request, **kwargs)
                return sent.answer

        call_done = begin_call(MODEL_CALLS)
        started = _now()
        t0 = time.monotonic()
        response: Any = None
        error_status: int | None = None
        raised: BaseException | None = None
        trail = HopTrail(str(request.url))
        try:
            with _owning_send(request, trail):
                response = original(request, **kwargs)
        except BaseException as exc:
            # BaseException: a cancelled task (CancelledError) or Ctrl-C never got a
            # response either; recording it as a success is review capture-runners-05.
            error_status = 599
            raised = exc
            raise
        finally:
            self._record(request, response, started,
                         int((time.monotonic() - t0) * 1000), error_status, raised, t0)
            record_hop_events(self.library, trail)
            call_done()
        return response

    @abandonment_safe
    async def _wrapped_send_async(
        self, request: Any, original: Any = None, **kwargs: Any
    ) -> Any:
        if original is None:
            raise RuntimeError("original send function required")
        if not self._should_record(request):
            with _unrecorded(self.library, request) as sent:
                sent.answer = await original(request, **kwargs)
                return sent.answer

        call_done = begin_call(MODEL_CALLS)
        started = _now()
        t0 = time.monotonic()
        response: Any = None
        error_status: int | None = None
        raised: BaseException | None = None
        trail = HopTrail(str(request.url))
        try:
            with _owning_send(request, trail):
                response = await original(request, **kwargs)
        except BaseException as exc:
            # BaseException: a cancelled task (CancelledError) or Ctrl-C never got a
            # response either; recording it as a success is review capture-runners-05.
            error_status = 599
            raised = exc
            raise
        finally:
            self._record(request, response, started,
                         int((time.monotonic() - t0) * 1000), error_status, raised, t0)
            record_hop_events(self.library, trail)
            call_done()
        return response


def _sent_content(request: Any) -> bytes | None:
    """The request body, or ``None`` for a multipart or generator body that was
    streamed: ``request.content`` then raises, and reading it would consume it."""
    try:
        value = getattr(request, "content", b"")
    except Exception:  # noqa: BLE001 -- httpx.RequestNotRead
        return None
    return bytes(value) if isinstance(value, (bytes, bytearray)) else b""


def _buffered_content(response: Any) -> bytes | None:
    """The body an httpx response has already read, without doing any I/O.

    Read from the instance ``__dict__`` only (``_content``), so a property that
    would read the stream never runs; ``None`` when the body is still unread.
    """
    try:
        value = vars(response).get("_content")
    except TypeError:
        return None
    return bytes(value) if isinstance(value, (bytes, bytearray)) else None


class _OllamaSink:
    """Where a wrapped Ollama body's bytes go: split into objects, folded, and
    recorded once when the read ends (``_StreamState``). Never raises."""

    def __init__(self, state: _StreamState, acc: OllamaAccumulator, encoding: str) -> None:
        self._state = state
        self._acc = acc
        self._splitter = NdjsonSplitter()
        self.not_recorded: str | None = None
        if encoding not in ("", "identity"):
            self.not_recorded = f"content-encoding {encoding!r} is not decoded by capture"
        self._finished = False

    def feed(self, data: Any) -> None:
        if self.not_recorded is not None:
            return
        try:
            for obj in self._splitter.feed(bytes(data)):
                self._state.add(obj)
            if self._splitter.failed is not None:
                self.not_recorded = self._splitter.failed
            else:
                self._acc.signature.feed_lines(bytes(data))
        except Exception:  # noqa: BLE001 -- capture must never fail the workload
            self.not_recorded = "the response body could not be parsed"

    def finish(self, error: BaseException | None = None, *, exhausted: bool = False) -> None:
        if self._finished:
            return
        self._finished = True
        try:
            if self.not_recorded is None:
                for obj in self._splitter.flush():
                    self._state.add(obj)
                if self._splitter.failed is not None:
                    self.not_recorded = self._splitter.failed
            # Complete: the workload read the body to its end and it held the
            # done object. Closed early (or failed): not complete, even when the
            # transport had already delivered the done object.
            self._state.finish(complete=exhausted and self._acc.done, error=error)
        except Exception:  # noqa: BLE001 -- capture must never fail the workload
            pass


class _WireTeeSink:
    """The tee-side face of a generic-wire body (ADR-0324): bytes go to the
    ``WireBodySink`` through ``_StreamState``, which records once when the read ends."""

    def __init__(self, state: _StreamState) -> None:
        self._state = state

    def feed(self, data: Any) -> None:
        self._state.add(data)

    def finish(self, error: BaseException | None = None, *, exhausted: bool = False) -> None:
        self._state.finish(complete=exhausted, error=error)


def _make_stream_wrappers(module: Any) -> tuple[type, type] | None:
    """Byte-stream wrappers deriving from *module*'s own stream base classes
    (``Response.iter_raw`` / ``aiter_raw`` check ``isinstance``). They yield the
    inner stream's bytes unchanged, in the workload's own read, and copy them
    to an :class:`_OllamaSink`; nothing is read ahead or buffered for the
    workload."""
    base_sync = getattr(module, "SyncByteStream", None)
    base_async = getattr(module, "AsyncByteStream", None)
    if not (isinstance(base_sync, type) and isinstance(base_async, type)):
        return None

    class _SyncTee(base_sync):  # type: ignore[misc, valid-type]
        def __init__(self, inner: Any, sink: _OllamaSink | _WireTeeSink) -> None:
            self._nf_inner = inner
            self._nf_sink = sink

        def __iter__(self) -> Iterator[bytes]:
            try:
                for chunk in self._nf_inner:
                    self._nf_sink.feed(chunk)
                    yield chunk
            except Exception as exc:  # the stream failed part-way: record why
                self._nf_sink.finish(error=exc)
                raise
            self._nf_sink.finish(exhausted=True)

        def close(self) -> None:
            try:
                self._nf_sink.finish()
            finally:
                self._nf_inner.close()

        def __del__(self) -> None:
            try:  # collected, neither read to its end nor closed
                self._nf_sink.finish(error=ResponseNotRead())
            except Exception:  # noqa: BLE001
                # A finaliser must not raise, and a collected stream has no caller to report to.
                pass

    class _AsyncTee(base_async):  # type: ignore[misc, valid-type]
        def __init__(self, inner: Any, sink: _OllamaSink | _WireTeeSink) -> None:
            self._nf_inner = inner
            self._nf_sink = sink

        async def __aiter__(self) -> AsyncIterator[bytes]:
            try:
                async for chunk in self._nf_inner:
                    self._nf_sink.feed(chunk)
                    yield chunk
            except Exception as exc:  # the stream failed part-way: record why
                self._nf_sink.finish(error=exc)
                raise
            self._nf_sink.finish(exhausted=True)

        async def aclose(self) -> None:
            try:
                self._nf_sink.finish()
            finally:
                await self._nf_inner.aclose()

        def __del__(self) -> None:
            try:  # collected, neither read to its end nor closed
                self._nf_sink.finish(error=ResponseNotRead())
            except Exception:  # noqa: BLE001
                # A finaliser must not raise, and a collected stream has no caller to report to.
                pass

    return _SyncTee, _AsyncTee


class Httpx2Hook(HttpxHook):
    """Records requests sent through ``httpx2`` clients (``openai`` 3.x default).

    Same records, same ADR-0305 roles as :class:`HttpxHook`; network events
    carry ``library="httpx2"``. A no-op when ``httpx2`` is not importable.
    """

    module_name: ClassVar[str] = "httpx2"
    library: ClassVar[str] = "httpx2"
