"""``requests`` capture hook (wire-level layer).

Wraps :meth:`requests.Session.send` and records every outbound request whose
URL matches the active URL registry. Mirrors :class:`HttpxHook` exactly —
the only difference is the SDK boundary that's patched.

Coverage rationale: every code path in ``requests`` (``requests.get``,
``Session.post``, ``Session.request``, et al.) ultimately calls
``Session.send(prepared_request, **kwargs)``. Patching that one method
catches the long tail (LangChain HTTP adapters, LlamaIndex REST clients,
``boto3.client('bedrock-runtime')`` for AWS, vendor SDKs that ship over
``requests``).

``Session.send`` follows redirects by calling itself for each hop. Those hops are
not recorded as calls: as in the httpx and aiohttp hooks there is one record per call
the workload made, with the final status. A hop to another scheme, host or port gets
a network event of its own (:mod:`._hops`). A hop is known because ``requests`` calls
``rebuild_method`` and ``rebuild_auth`` with it just before sending it
(:class:`_SendTrail`), so a request a response hook makes meanwhile is still recorded.

A redirect that is a call of its own (one sent by a host outside the registry, or
``response.next`` sent by the program) is recorded without its query and fragment too.
So is every later send of that request, or of a ``copy()`` of it: the flag
:data:`_REDIRECTED` stays on the request, even if the program then changes its URL.

Not known as redirects, so recorded per hop with the query: the hops of a ``Session``
subclass that overrides both ``rebuild_method`` and ``rebuild_auth`` without calling
``super``, or that overrides ``resolve_redirects`` to build them itself; and a request
the program builds from a redirect's URL.
"""
from __future__ import annotations

import functools
import json
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from novafabric.capture._ulid import new_ulid
from novafabric.capture.event_recorder import _is_ai_api, get_current_recorder, get_current_writer
from novafabric.capture.events import url_without_query
from novafabric.capture.hooks._bedrock import bedrock_surface
from novafabric.capture.hooks._fail_open import (
    MODEL_CALLS_STREAM,
    fail_open,
    note_capture_failure,
)
from novafabric.capture.hooks._hops import HopTrail, record_hop_events
from novafabric.capture.hooks._layering import claim_higher_layer
from novafabric.capture.hooks._lifecycle import MODEL_CALLS, begin_call
from novafabric.capture.hooks._otel_genai import (
    build_record_envelope,
    extract_request_attributes,
    safe_response_size,
)
from novafabric.capture.hooks._sdk_streams import CaptureBinding, _StreamState
from novafabric.capture.hooks._unlisted_host import (
    UnlistedCall,
    answering,
    call_being_sent,
    call_of,
    expect_hop,
    note_unlisted_model_call,
    remember_call,
    take_hop,
)
from novafabric.capture.hooks._url_registry import (
    UrlRegistry,
    load_url_registry,
)
from novafabric.capture.hooks._wire_body import (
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


_LIBRARY = "requests"
NETWORK_EVENTS_STREAM = "network_events.jsonl"


@dataclass
class _SendTrail(HopTrail):
    """The hops of one recorded ``send``, and the hop it is about to send. Kept here
    and not on the request, which can outlive the ``send`` (``response.next``)."""

    next_hop: Any = None


#: The redirect hops of the ``send`` this context is recording; ``None`` outside one.
_recording_send: ContextVar[_SendTrail | None] = ContextVar(
    "novafabric_requests_send", default=None
)
#: Set to ``True`` on a ``PreparedRequest`` a redirect made, and never removed.
_REDIRECTED = "_novafabric_redirected"


@contextmanager
def _sending(recorded: _SendTrail | None) -> Iterator[None]:
    token = _recording_send.set(recorded)
    try:
        yield
    finally:
        _recording_send.reset(token)


def _flag_redirected(prepared_request: Any) -> None:
    getattr(prepared_request, "__dict__", {})[_REDIRECTED] = True


def _is_redirected(prepared_request: Any) -> bool:
    return _REDIRECTED in getattr(prepared_request, "__dict__", {})


def _note_hop(prepared_request: Any) -> None:
    """``requests`` made *prepared_request* to follow a redirect."""
    _flag_redirected(prepared_request)
    expect_hop(prepared_request, call_being_sent())
    trail = _recording_send.get()
    if trail is not None:
        trail.next_hop = prepared_request


def _take_hop(prepared_request: Any) -> HopTrail | None:
    """The trail of the ``send`` being recorded, when this request is its next hop.
    Taken once, so that the same request sent again is recorded."""
    trail = _recording_send.get()
    if trail is None or trail.next_hop is not prepared_request:
        return None
    trail.next_hop = None
    return trail


def _send_hop(
    trail: HopTrail, prepared_request: Any, original: Any, kwargs: dict[str, Any]
) -> Any:
    """Send one redirect hop, noting on *trail* where it went and how it answered."""
    with fail_open(_LIBRARY, NETWORK_EVENTS_STREAM):
        trail.open(str(prepared_request.method or "UNKNOWN"), str(prepared_request.url))
    status: int | None = 599
    size: int | None = None
    try:
        response = original(prepared_request, **kwargs)
        status = getattr(response, "status_code", None)
        size = safe_response_size(response)
        return response
    finally:
        trail.close(status, size)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class RequestsHook:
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
        self._original_send: Any = None
        self._redirect_patches: list[tuple[Any, str, Any]] = []

    def install(self) -> None:
        try:
            import requests
            self._original_send = requests.Session.send
            hook_self = self

            @functools.wraps(self._original_send)
            def patched_send(
                session_self: Any, prepared_request: Any, **kwargs: Any
            ) -> Any:
                original_bound = hook_self._original_send.__get__(
                    session_self, type(session_self)
                )
                return hook_self._wrapped_send(
                    prepared_request, original=original_bound, **kwargs
                )

            requests.Session.send = patched_send  # type: ignore[method-assign, assignment]
        except (ImportError, AttributeError):
            pass
        self._install_hop_markers()

    def _install_hop_markers(self) -> None:
        """Note each redirect hop ``resolve_redirects`` prepares, and keep the flag on
        copies (see the module docstring). Each patch stands alone: a ``requests``
        without one of these methods keeps the others."""

        def noting(original: Any) -> Any:
            @functools.wraps(original)
            def patched(
                session_self: Any, prepared_request: Any, *args: Any, **kwargs: Any
            ) -> Any:
                with fail_open(_LIBRARY, NETWORK_EVENTS_STREAM):
                    _note_hop(prepared_request)
                return original(session_self, prepared_request, *args, **kwargs)

            return patched

        def copying(original: Any) -> Any:
            @functools.wraps(original)
            def patched(request_self: Any, *args: Any, **kwargs: Any) -> Any:
                copied = original(request_self, *args, **kwargs)
                with fail_open(_LIBRARY, NETWORK_EVENTS_STREAM):
                    if _is_redirected(request_self):
                        _flag_redirected(copied)
                        remember_call(copied, call_of(request_self))
                return copied

            return patched

        try:
            from requests.models import PreparedRequest
            from requests.sessions import SessionRedirectMixin
        except ImportError:
            return
        for owner, name, wrap in (
            (SessionRedirectMixin, "rebuild_method", noting),
            # For a subclass that overrides ``rebuild_method`` without ``super``.
            (SessionRedirectMixin, "rebuild_auth", noting),
            (PreparedRequest, "copy", copying),
        ):
            original = getattr(owner, name, None)
            if original is not None:
                setattr(owner, name, wrap(original))
                self._redirect_patches.append((owner, name, original))

    def uninstall(self) -> None:
        while self._redirect_patches:
            owner, name, original_method = self._redirect_patches.pop()
            setattr(owner, name, original_method)
        if self._original_send is None:
            return
        try:
            import requests
            requests.Session.send = self._original_send  # type: ignore[method-assign]
        except (ImportError, AttributeError):
            pass
        finally:
            self._original_send = None

    def _target_url(self, prepared_request: Any) -> tuple[str | None, UnlistedCall | None]:
        """The URL to record, or ``None`` to pass the call through, then with the call
        when its loss was counted. Never raises:
        a classification failure (a custom registry, an odd request object)
        loses the record, never the user's request (ADR-0021)."""
        try:
            url = str(getattr(prepared_request, "url", ""))
            if self._registry.is_known(url):
                return url, None
        except Exception as exc:  # noqa: BLE001 -- capture must never block the workload
            note_capture_failure(_LIBRARY, MODEL_CALLS_STREAM, exc)
            return None, None
        with fail_open(_LIBRARY, MODEL_CALLS_STREAM):
            if _is_redirected(prepared_request):
                # A hop is the call already counted, whether ``send`` follows the redirect
                # or the workload sends ``response.next``.
                earlier = take_hop(prepared_request, url)
                if earlier is not None:
                    return None, earlier
            return None, note_unlisted_model_call(
                _LIBRARY, getattr(prepared_request, "method", ""), url,
                lambda: getattr(prepared_request, "body", None),
            )
        return None, None

    def _wrapped_send(
        self, prepared_request: Any, original: Any = None, **kwargs: Any
    ) -> Any:
        outer = _take_hop(prepared_request)
        if outer is not None and original is not None:
            # The outer ``send`` records it, and still holds the layer claim.
            return _send_hop(outer, prepared_request, original, kwargs)

        url, unlisted = self._target_url(prepared_request)
        if url is None:
            if original is not None:
                # Even passthroughs must claim the layer so a lower hook
                # (e.g. Urllib3Hook) does not also record the same call.
                # ``_sending(None)``: nothing records this send, so none of its
                # redirect hops may be skipped as part of an enclosing one.
                with claim_higher_layer(), _sending(None), answering(unlisted) as sent:
                    sent.answer = original(prepared_request, **kwargs)
                    return sent.answer
            raise RuntimeError("original send function required")
        if _is_redirected(prepared_request):
            url = url_without_query(url)

        call_done = begin_call(MODEL_CALLS)
        started = _now()
        t0 = time.monotonic()
        response: Any = None
        error_status: int | None = None
        trail = _SendTrail(url)
        try:
            with claim_higher_layer(), _sending(trail):
                response = original(prepared_request, **kwargs) if original else None
        except BaseException:
            # BaseException: a cancelled task (CancelledError) or Ctrl-C never got a
            # response either; recording it as a success is review capture-runners-05.
            # Connection failures, timeouts, TLS errors — record the attempt
            # so the audit trail is complete, then re-raise. Mirrors the
            # try/finally pattern in _aiohttp.py and _urllib3.py.
            error_status = 599
            raise
        finally:
            self._record(prepared_request, response, url, started,
                         int((time.monotonic() - t0) * 1000), error_status, t0)
            record_hop_events(_LIBRARY, trail)
            call_done()
        return response

    def _record(
        self, prepared_request: Any, response: Any, url: str, started: str,
        duration_ms: int, error_status: int | None, t0: float | None = None,
    ) -> None:
        """Write the model-call record and the network event. Never raises:
        the response or the transport's exception passes through unchanged."""
        status_code = 0
        with fail_open(_LIBRARY, MODEL_CALLS_STREAM):
            try:
                raw_body = getattr(prepared_request, "body", None) or b"{}"
                body: Any = json.loads(raw_body) if isinstance(raw_body, (bytes, str)) else {}
            except Exception:  # noqa: BLE001 -- a non-JSON body records no attributes
                body = {}
            if not isinstance(body, dict):
                body = {}
            # ``response is None``, never ``not response``: a requests
            # ``Response`` is falsy for every 4xx/5xx (``__bool__`` is ``.ok``),
            # which recorded a 503 as status 0 and ``"success"``.
            status_code = (
                error_status
                if error_status is not None
                else getattr(response, "status_code", 200) if response is not None else 0
            )
            system = self._registry.gen_ai_system(url)
            generic = records_body(
                system, in_sdk_call=current_sdk_call_id() is not None,
                dedicated=bedrock_surface(url, system) is not None,
            )
            if not generic:
                if not self._defer_request_only_record(
                    prepared_request, url, body, response, status_code, started, t0
                ):
                    self._write_record(prepared_request, url, body, status_code, started,
                                       duration_ms)
            elif not self._defer_wire_record(
                prepared_request, url, body, response, status_code, started, t0
            ):
                self._write_record(
                    prepared_request, url, body, status_code, started, duration_ms,
                    wire=_buffered_wire(response, error_status),
                )

        # Record a NetworkEvent in the active capsule (fail-open).
        with fail_open(_LIBRARY, NETWORK_EVENTS_STREAM):
            _recorder = get_current_recorder()
            if _recorder is not None:
                _parsed = urlparse(url)
                _recorder.record_network_event(
                    method=getattr(prepared_request, "method", "UNKNOWN") or "UNKNOWN",
                    url=url,
                    host=_parsed.hostname or "",
                    port=_parsed.port,
                    status_code=status_code if status_code != 0 else None,
                    response_size_bytes=safe_response_size(response),
                    duration_ms=float(duration_ms),
                    library=_LIBRARY,
                    is_ai_api=_is_ai_api(url),
                )


    # ── records ──────────────────────────────────────────────────────────

    def _write_record(
        self, prepared_request: Any, url: str, body: dict[str, Any], status_code: int,
        started: str, duration_ms: int, *, wire: dict[str, Any] | None = None,
        stream_error: BaseException | None = None,
    ) -> None:
        """One model-call record; ``wire`` (ADR-0324): ``apply_response`` keywords of a
        generic-wire call, whose record also carries the match key."""
        record = build_record_envelope(
            model_call_id=new_ulid(),
            parent_span_id=self._parent_span_id,
            started_at=started,
            finished_at=_now(),
            duration_ms=duration_ms,
            status="success" if 0 < status_code < 300 else "error",
        )
        record.update(extract_request_attributes(
            body, url=url, gen_ai_system=self._registry.gen_ai_system(url),
        ))
        if wire is not None:
            mark_generic(record, str(getattr(prepared_request, "method", "") or ""), url,
                         getattr(prepared_request, "body", None))
            apply_wire_response(record, status=status_code, **wire)
        if stream_error is not None:
            mark_read_error(record, stream_error)
        get_current_writer(self._writer).append_model_call(stamp_wire_record(record))

    def _defer_request_only_record(
        self, prepared_request: Any, url: str, body: dict[str, Any], response: Any,
        status_code: int, started: str, t0: float | None,
    ) -> bool:
        """A call whose response requests does not copy: record it when the read of a
        ``stream=True`` body ends, so that a body that breaks is not a success."""
        from novafabric.capture.hooks._urllib3 import _defer_until_read

        def write(duration_ms: int, error: BaseException | None) -> None:
            with fail_open(_LIBRARY, MODEL_CALLS_STREAM):
                self._write_record(prepared_request, url, body, status_code, started,
                                   duration_ms, stream_error=error)

        if isinstance(getattr(response, "_content", None), (bytes, bytearray)):
            return False
        return _defer_until_read(
            getattr(response, "raw", None), status_code, t0, write, CaptureBinding.capture())

    def _defer_wire_record(
        self, prepared_request: Any, url: str, body: dict[str, Any], response: Any,
        status_code: int, started: str, t0: float | None,
    ) -> bool:
        """Watch a ``stream=True`` body as the workload reads it; record when the read ends.

        True when the record is now deferred; False to record now (no response, a body
        already read, or a raw body whose reads cannot be shadowed). A body that is not
        kept (recording off, a content encoding capture does not decode) is watched all
        the same: the read can still fail."""
        from novafabric.capture.hooks._urllib3 import _can_shadow, _shadow_body_reads

        if response is None:
            return False
        if isinstance(vars(response).get("_content"), (bytes, bytearray)):
            return False
        raw = getattr(response, "raw", None)
        if raw is None or not _can_shadow(raw):
            return False
        headers = getattr(response, "headers", None)
        # urllib3 inflates what the workload asks it to decode (br/zstd when installed).
        sink = WireBodySink(
            encoding=content_encoding(headers),
            library_decodes=getattr(raw, "CONTENT_DECODERS", ()),
            not_recorded=recording_off_reason(),
        )
        start_t = t0 if t0 is not None else time.monotonic()
        reason = str(getattr(response, "reason", "") or "")

        def done(
            folded: WireBodySink, _count: int, _first_ms: int | None, complete: bool,
            error: BaseException | None = None,
        ) -> None:
            with fail_open(_LIBRARY, MODEL_CALLS_STREAM):
                self._write_record(
                    prepared_request, url, body, status_code, started,
                    int((time.monotonic() - start_t) * 1000),
                    wire={
                        "reason": reason, "headers": headers, "sink": folded,
                        "streamed": True, "complete": complete,
                        "not_recorded": read_failure_reason(error),
                    },
                    stream_error=error,
                )

        state = _StreamState(sink, done, CaptureBinding.capture(), owed=True)
        return _shadow_body_reads(
            raw, state.add, state.finish,
            decoding=lambda flag: setattr(sink, "decoded", flag),
        )


def _buffered_wire(response: Any, error_status: int | None) -> dict[str, Any]:
    """``apply_response`` keywords for a response whose body requests already read."""
    if response is None or error_status is not None:
        return {"reason": "", "headers": None, "sink": None, "streamed": False,
                "complete": False, "not_recorded": "the request raised before a response"}
    content = vars(response).get("_content")
    sink: WireBodySink | None = None
    why: str | None = None
    if isinstance(content, (bytes, bytearray)):
        sink = WireBodySink()
        sink.add(content)
    else:
        why = "the response body was not read"
    return {"reason": str(getattr(response, "reason", "") or ""),
            "headers": getattr(response, "headers", None), "sink": sink,
            "streamed": False, "complete": True, "not_recorded": why}
