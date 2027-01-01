"""``urllib.request`` capture hook (experimental).

A ``POST`` to a URL-registry model host gets one generic-wire model-call record
(ADR-0324) and a network event. The reply is copied as the workload reads it, and
nothing is read ahead: a reply the workload never reads is recorded as not read.
Mocked replay does not intercept ``urllib.request``, so the record says it was made
through a surface replay does not serve.

No prompt or reply text is stored unless the run started at
``NOVA_CAPTURE_LEVEL=forensic``, the existing content opt-in. Below it the record
goes through the minimized content projection (:mod:`~novafabric.capture.
_content_projection`): model, status, timing, token counts and character counts stay,
with keyed commitments when the installation has a content-digest key. The reply is
still copied in memory, to read its token counts.

A model call to any other host (:mod:`._unlisted_host`) is not recorded: it is
counted as a dropped ``model-calls.jsonl`` record, so that the capsule does not read
as complete.

:meth:`urllib.request.AbstractHTTPHandler.do_open` is the one funnel of ``urlopen``
and ``build_opener`` for http and https. ``http.client`` used directly is not seen.
"""
from __future__ import annotations

import functools
import http.client
import json
import threading
import time
import urllib.request
import weakref
from collections.abc import Callable
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from novafabric.capture._content_policy import ContentRetention, RunContentPolicy, _load_key
from novafabric.capture._content_projection import apply_content_policy
from novafabric.capture._ulid import new_ulid
from novafabric.capture.event_recorder import _is_ai_api, get_current_recorder, get_current_writer
from novafabric.capture.events import url_without_query
from novafabric.capture.hooks._bedrock import bedrock_surface
from novafabric.capture.hooks._fail_open import (
    MODEL_CALLS_STREAM,
    fail_open,
)
from novafabric.capture.hooks._lifecycle import MODEL_CALLS, begin_call
from novafabric.capture.hooks._otel_genai import (
    build_record_envelope,
    extract_request_attributes,
    safe_response_size,
)
from novafabric.capture.hooks._sdk_streams import CaptureBinding, ResponseNotRead, _StreamState
from novafabric.capture.hooks._unlisted_host import (
    UnlistedCall,
    answering,
    call_of,
    expect_hop,
    note_unlisted_model_call,
    remember_call,
    take_hop,
)
from novafabric.capture.hooks._url_registry import UrlRegistry, load_url_registry
from novafabric.capture.hooks._urllib3 import _TAP, _Reads
from novafabric.capture.hooks._wire_body import (
    WireBodySink,
    content_encoding,
    mark_generic,
    mark_read_error,
    read_failure_reason,
    recording_off_reason,
    records_body,
    unserved_sdk_call,
)
from novafabric.capture.hooks._wire_body import apply_response as apply_wire_response
from novafabric.capture.record_roles import current_sdk_call_id, stamp_wire_record
from novafabric.capture.run_settings import run_settings
from novafabric.policies.capture_level import CaptureLevel

if TYPE_CHECKING:
    from novafabric.capture.capsule import CapsuleWriter

_LIBRARY = "urllib"
NETWORK_EVENTS_STREAM = "network_events.jsonl"
#: What the record names as the surface mocked replay does not serve.
_SURFACE = "urllib.request"
#: The instance attribute that holds a call: on a redirect hop the :class:`_Call` it
#: continues, on a response the :class:`_Watch` that records it.
_CALL = "_novafabric_call"
#: The ``http.client.HTTPResponse`` methods through which a body is read or ended.
_COPIED = ("read", "read1", "readinto", "readline", "close")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _opted_in(writer: Any) -> bool:
    """The content opt-in: the run started at ``NOVA_CAPTURE_LEVEL=forensic``."""
    return run_settings(writer).level is CaptureLevel.FORENSIC


class _Call:
    """One ``POST`` to a registry model host, until its record is written."""

    def __init__(self, url: str, body: bytes | None) -> None:
        self.url = url
        self.body = body
        self.started = _now()
        self.t0 = time.monotonic()
        #: Records a redirect hop that is made and never sent.
        self.unsent: weakref.finalize[Any, Any] | None = None


class _Watch:
    """What one response's read records; a followed redirect hands the call on."""

    def __init__(self, call: _Call) -> None:
        self.call = call
        self.handed_over = False


class UrllibHook:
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
        self._original_do_open: Any = None
        self._original_redirect: Any = None
        self._withheld: RunContentPolicy | None = None

    def install(self) -> None:
        original = urllib.request.AbstractHTTPHandler.do_open
        self._original_do_open = original
        hook_self = self

        @functools.wraps(original)
        def patched_do_open(
            handler: Any, http_class: Any, req: Any, **http_conn_args: Any
        ) -> Any:
            send = functools.partial(original, handler, http_class, req, **http_conn_args)
            call = hook_self._claim(req)
            if call is not None:
                return hook_self._send(call, req, send)
            with answering(hook_self._count(req)) as sent:
                sent.answer = send()
                return sent.answer

        urllib.request.AbstractHTTPHandler.do_open = patched_do_open  # type: ignore[method-assign, assignment]

        redirect = urllib.request.HTTPRedirectHandler.redirect_request
        self._original_redirect = redirect

        @functools.wraps(redirect)
        def patched_redirect(handler: Any, req: Any, *args: Any, **kwargs: Any) -> Any:
            hop = redirect(handler, req, *args, **kwargs)
            if hop is not None:
                with fail_open(_LIBRARY, MODEL_CALLS_STREAM):
                    expect_hop(hop, call_of(req))
                    hook_self._hand_over(hop, *args)
            return hop

        urllib.request.HTTPRedirectHandler.redirect_request = patched_redirect  # type: ignore[method-assign, assignment]

    def uninstall(self) -> None:
        if self._original_do_open is None:
            return
        urllib.request.AbstractHTTPHandler.do_open = self._original_do_open  # type: ignore[method-assign]
        self._original_do_open = None
        if self._original_redirect is not None:  # None: install() failed half way
            urllib.request.HTTPRedirectHandler.redirect_request = self._original_redirect  # type: ignore[method-assign]
            self._original_redirect = None

    def _claim(self, req: Any) -> _Call | None:
        """The call to record for *req*: a ``POST`` to a registry host, or the redirect
        hop of one. Never raises."""
        with fail_open(_LIBRARY, MODEL_CALLS_STREAM):
            carried: _Call | None = vars(req).pop(_CALL, None)
            if carried is not None:
                if carried.unsent is not None:
                    carried.unsent.detach()
                return carried
            # Inside an SDK call scope the SDK hook writes the record (ADR-0305).
            if current_sdk_call_id() is not None or req.get_method() != "POST":
                return None
            if not self._registry.is_known(req.full_url):
                return None
            data = req.data
            # A file or an iterable body is the workload's to consume, once.
            body = bytes(data) if isinstance(data, (bytes, bytearray, memoryview)) else None
            return _Call(req.full_url, body)
        return None

    def _count(self, req: Any) -> UnlistedCall | None:
        """Count *req* if it is a model call to a host the registry does not list.
        Never raises."""
        with fail_open(_LIBRARY, MODEL_CALLS_STREAM):
            earlier = take_hop(req, req.full_url)
            if earlier is not None:
                return earlier
            if current_sdk_call_id() is not None or req.get_method() != "POST":
                return None
            if not self._registry.is_known(req.full_url):
                call = note_unlisted_model_call(
                    _LIBRARY, "POST", req.full_url, lambda: req.data
                )
                remember_call(req, call)
                return call
        return None

    def _send(self, call: _Call, req: Any, send: Callable[[], Any]) -> Any:
        """Send, then leave the record to be written when the reply has been read."""
        call_done = begin_call(MODEL_CALLS)
        started = time.monotonic()
        try:
            try:
                with answering(None):
                    response = send()
            except BaseException:
                self._record_request(call, req, None, 599, started)
                self._write(call, status=599,
                            not_recorded="the request raised before a response")
                raise
            self._record_request(
                call, req, response, getattr(response, "status", None), started)
            if not self._watch(call, response):
                self._write(call, status=getattr(response, "status", 0) or 0,
                            not_recorded="the response body was not read")
            return response
        finally:
            call_done()

    def _watch(self, call: _Call, response: Any) -> bool:
        """Copy what the workload reads of *response*; record when the read ends.
        False when this response cannot be watched (nothing is changed then)."""
        with fail_open(_LIBRARY, MODEL_CALLS_STREAM):
            if not isinstance(response, http.client.HTTPResponse):
                return False
            attributes = vars(response)
            if any(name in attributes for name in (*_COPIED, _TAP)):
                return False  # already copied, or patched by someone else
            copying = _copying_class(type(response))
            status, reason, headers = response.status, response.reason, response.headers
            watch = _Watch(call)
            sink = WireBodySink(
                encoding=content_encoding(headers), not_recorded=recording_off_reason()
            )

            def done(
                folded: WireBodySink, _count: int, _first_ms: int | None, complete: bool,
                error: BaseException | None = None,
            ) -> None:
                if not watch.handed_over:
                    self._write(call, status=status, reason=reason, headers=headers,
                                sink=folded, complete=complete, error=error)

            state = _StreamState(sink, done, CaptureBinding.capture(), owed=True)
            reads = _Reads(state.add, state.finish, None)
            attributes[_CALL] = watch
            attributes[_TAP] = reads
            response.__class__ = copying
            # Not at exit: a response still held then was not read (``end_open_reads``).
            weakref.finalize(response, reads.end, ResponseNotRead()).atexit = False
            return True
        return False

    def _hand_over(
        self, hop: Any, fp: Any = None, code: int = 0, msg: str = "", headers: Any = None,
        *_: Any,
    ) -> None:
        """``urllib`` made *hop* to follow the redirect *fp* of a recorded call: one
        record per call, with the final reply. The arguments after *hop* are those of
        ``redirect_request``."""
        watch = getattr(fp, "__dict__", {}).get(_CALL)
        if watch is None:
            return
        call = watch.call
        vars(hop)[_CALL] = call
        # The loop limit can still refuse the hop: the redirect is then the last reply.
        call.unsent = weakref.finalize(
            hop, functools.partial(
                CaptureBinding.capture().run, functools.partial(
                    self._write, call, status=code, reason=msg, headers=headers,
                    not_recorded="the redirect was not followed",
                )
            )
        )
        watch.handed_over = True

    def _record_request(
        self, call: _Call, req: Any, response: Any, status: int | None, started: float
    ) -> None:
        """The network event of one request sent, a redirect hop included. Never raises."""
        with fail_open(_LIBRARY, NETWORK_EVENTS_STREAM):
            recorder = get_current_recorder()
            if recorder is None:
                return
            # A hop's URL is the server's choice, and a query can hold what was asked:
            # only an opted-in run keeps the query of the request the workload made.
            if req.full_url == call.url and _opted_in(get_current_writer(self._writer)):
                url = call.url
            else:
                url = url_without_query(req.full_url)
            parsed = urlparse(url)
            recorder.record_network_event(
                method=req.get_method(),
                url=url,
                host=parsed.hostname or "",
                port=parsed.port,
                status_code=status,
                response_size_bytes=safe_response_size(response),
                duration_ms=float(int((time.monotonic() - started) * 1000)),
                library=_LIBRARY,
                is_ai_api=_is_ai_api(url),
            )

    def _write(
        self, call: _Call, *, status: int, reason: str = "", headers: Any = None,
        sink: WireBodySink | None = None, complete: bool = False,
        error: BaseException | None = None, not_recorded: str | None = None,
    ) -> None:
        """Write the model-call record. Never raises."""
        duration_ms = int((time.monotonic() - call.t0) * 1000)
        with fail_open(_LIBRARY, MODEL_CALLS_STREAM):
            try:
                body = json.loads(call.body) if call.body else {}
            except Exception:  # noqa: BLE001 -- a non-JSON body records no attributes
                body = {}
            if not isinstance(body, dict):
                body = {}
            record = build_record_envelope(
                model_call_id=new_ulid(),
                parent_span_id=self._parent_span_id,
                started_at=call.started,
                finished_at=_now(),
                duration_ms=duration_ms,
                status="success" if 0 < status < 300 else "error",
            )
            system = self._registry.gen_ai_system(call.url)
            record.update(extract_request_attributes(body, url=call.url, gen_ai_system=system))
            if records_body(system, in_sdk_call=False,
                            dedicated=bedrock_surface(call.url, system) is not None):
                with unserved_sdk_call(_SURFACE):
                    mark_generic(record, "POST", call.url, call.body)
                content_type = str((headers.get("content-type", "") if headers else "") or "")
                apply_wire_response(
                    record, status=status, reason=reason, headers=headers, sink=sink,
                    streamed=any(s in content_type for s in ("event-stream", "ndjson")),
                    complete=complete,
                    not_recorded=not_recorded or read_failure_reason(error),
                )
            if error is not None:
                mark_read_error(record, error)
            writer = get_current_writer(self._writer)
            record = stamp_wire_record(record)
            policy = getattr(writer, "content_policy", None)
            # A run with a content policy of its own is projected by its writer, once.
            if (policy is None or policy.is_legacy) and not _opted_in(writer):
                record = apply_content_policy(record, self._withheld_policy())[0]
            writer.append_model_call(record)

    def _withheld_policy(self) -> RunContentPolicy:
        """The minimized policy, with the content-digest key when there is one. The key
        is read, never created."""
        if self._withheld is None:
            key, key_id, reason = _load_key(None, ())
            self._withheld = RunContentPolicy(
                ContentRetention.MINIMIZED, key=key, key_id=key_id, key_unavailable=reason
            )
        return self._withheld


@functools.lru_cache(maxsize=4)
def _copying_class(base: type) -> type:
    """*base* (an ``HTTPResponse`` class) with body-reading methods that report to the
    instance's ``_Reads``.

    A read inside another one (``readline`` of a chunked body calls ``read``) is not
    copied twice: only what the workload was given counts. The body has ended when a
    read leaves the response closed."""

    def copying(
        self: Any, call: Callable[[], Any], given: Callable[[Any], Any] = lambda r: r
    ) -> Any:
        reads: _Reads = vars(self)[_TAP]
        if threading.get_ident() in reads.readers:
            return call()
        result = reads.reading(call)
        with fail_open(_LIBRARY, MODEL_CALLS_STREAM):
            reads.copy(given(result))
            if self.isclosed():
                reads.end(exhausted=True)
        return result

    def read(self: Any, *args: Any, **kwargs: Any) -> Any:
        return copying(self, lambda: base.read(self, *args, **kwargs))  # type: ignore[attr-defined]

    def read1(self: Any, *args: Any, **kwargs: Any) -> Any:
        return copying(self, lambda: base.read1(self, *args, **kwargs))  # type: ignore[attr-defined]

    def readline(self: Any, *args: Any, **kwargs: Any) -> Any:
        return copying(self, lambda: base.readline(self, *args, **kwargs))  # type: ignore[attr-defined]

    def readinto(self: Any, b: Any) -> Any:
        return copying(
            self, lambda: base.readinto(self, b),  # type: ignore[attr-defined]
            lambda n: bytes(memoryview(b).cast("B")[: n or 0]),
        )

    def close(self: Any) -> Any:
        reads: _Reads = vars(self)[_TAP]
        if threading.get_ident() not in reads.readers:
            # ``io.IOBase`` closes a response nobody holds any more, and says so.
            reads.end(ResponseNotRead() if getattr(self, "_finalizing", False) else None)
        return base.close(self)  # type: ignore[attr-defined]

    namespace: dict[str, Any] = dict(
        zip(_COPIED, (read, read1, readinto, readline, close), strict=True)
    )
    namespace.update(__module__=base.__module__, __qualname__=base.__qualname__)
    return type(base)(base.__name__, (base,), namespace)
