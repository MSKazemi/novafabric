"""``aiohttp`` capture hook (wire-level layer, async).

Wraps :meth:`aiohttp.ClientSession._request` and records every outbound
request whose URL matches the active URL registry. Mirrors
:class:`HttpxHook` and :class:`RequestsHook` exactly — the only
difference is that ``_request`` is an async coroutine, so the wrapper
must also be async.

Coverage rationale: every code path in ``aiohttp``
(``session.get``, ``session.post``, ``session.request``, et al.)
ultimately calls ``ClientSession._request(method, url, **kwargs)``.
Patching that one method catches the long tail of async-first AI SDKs
(LangChain async paths, FastAPI agents, streaming clients).

This is RFC-0001 Option C, sub-track C-3.1.

By default the response is not recorded: the record holds the request attributes and
says so. With the content opt-in, ``NOVA_CAPTURE_LEVEL=forensic`` (no other level), a
logical model call to a registry host is recorded as a generic-wire call (ADR-0324,
experimental): the request's match key and the response, its body copied as the
workload reads it (:mod:`._aiohttp_wire`), the record written when that read ends.
``NOVAFABRIC_CAPTURE_WIRE_RESPONSES=off`` still records no body. Not recorded, with
the reason on the record: a redirected response, a request body that exists only by
consuming it, a body read compressed or before capture saw it.

Layering (C-3.2): the one request an ``httpx`` send makes through ``aiohttp``
(``httpx_aiohttp``, behind ``openai.DefaultAioHttpClient``) passes through
unrecorded; the httpx hook records it once. Any other aiohttp request is
recorded, including one an httpx event hook makes during the send
(:func:`~novafabric.capture.hooks._layering.take_claimed_request`).
"""
from __future__ import annotations

import functools
import json
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from novafabric.capture._ulid import new_ulid
from novafabric.capture.event_recorder import _is_ai_api, get_current_recorder, get_current_writer
from novafabric.capture.hooks._aiohttp_wire import (
    full_url,
    is_empty_body,
    is_websocket,
    request_body,
    tap_response,
    untappable_reason,
)
from novafabric.capture.hooks._bedrock import bedrock_surface
from novafabric.capture.hooks._fail_open import (
    MODEL_CALLS_STREAM,
    fail_open,
    note_capture_failure,
)
from novafabric.capture.hooks._hops import HopTrail, record_hop_events
from novafabric.capture.hooks._layering import take_claimed_request
from novafabric.capture.hooks._lifecycle import MODEL_CALLS, abandonment_safe, begin_call
from novafabric.capture.hooks._ollama import RESPONSE_NOT_RECORDED_EXT
from novafabric.capture.hooks._otel_genai import (
    build_record_envelope,
    extract_request_attributes,
    request_snapshot,
    safe_response_size,
)
from novafabric.capture.hooks._sdk_streams import CaptureBinding, _StreamState
from novafabric.capture.hooks._unlisted_host import answering, note_unlisted_model_call
from novafabric.capture.hooks._url_registry import (
    UrlRegistry,
    load_url_registry,
)
from novafabric.capture.hooks._wire_body import (
    WireBodySink,
    mark_generic,
    mark_read_error,
    read_failure_reason,
    recording_off_reason,
    records_body,
)
from novafabric.capture.hooks._wire_body import apply_response as apply_wire_response
from novafabric.capture.record_roles import current_sdk_call_id, stamp_wire_record
from novafabric.capture.run_settings import run_settings
from novafabric.policies.capture_level import CaptureLevel

if TYPE_CHECKING:
    from novafabric.capture.capsule import CapsuleWriter


_LIBRARY = "aiohttp"
NETWORK_EVENTS_STREAM = "network_events.jsonl"
_NOT_RECORDED = "aiohttp responses are not recorded"


#: The redirect hops of the request being recorded in this context.
_hop_trail: ContextVar[HopTrail | None] = ContextVar(
    "novafabric_aiohttp_hop_trail", default=None
)


@contextmanager
def _following(trail: HopTrail | None) -> Iterator[None]:
    """``None`` around a request that is not recorded, so that one made during a
    recorded request (by a middleware, say) adds nothing to its trail."""
    token = _hop_trail.set(trail)
    try:
        yield
    finally:
        with suppress(ValueError):  # closed from another context
            _hop_trail.reset(token)


def _new_trail(url: str) -> HopTrail:
    """The trail of a request for *url*, spelled as aiohttp will send it."""
    with fail_open(_LIBRARY, NETWORK_EVENTS_STREAM):
        from yarl import URL

        return HopTrail(str(URL(url)))
    return HopTrail(url)


def _bodies_opted_in(writer: Any) -> bool:
    """The content opt-in: the run started at ``NOVA_CAPTURE_LEVEL=forensic``."""
    return run_settings(writer).level is CaptureLevel.FORENSIC


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _extract_body(kwargs: dict[str, Any]) -> dict[str, Any]:
    """Best-effort JSON-body extraction from aiohttp request kwargs.

    aiohttp accepts the body via ``json=``, ``data=``, or as raw bytes
    on a custom payload. We only try to recover a dict — anything else
    falls back to an empty dict, same as the other wire-level hooks.
    """
    if "json" in kwargs and isinstance(kwargs["json"], dict):
        # Copied all the way down: a streamed call is recorded when its read ends, and a
        # chat loop appends the reply to the list it sent while reading it.
        return request_snapshot(kwargs["json"])
    raw = kwargs.get("data")
    if isinstance(raw, (bytes, str)):
        try:
            parsed = json.loads(raw)
        except Exception:
            # Not a JSON body: there are no request fields to read from it.
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _json_object(raw: bytes | None) -> dict[str, Any]:
    try:
        parsed = json.loads(raw) if raw else {}
    except Exception:  # noqa: BLE001 -- a non-JSON body records no attributes
        return {}
    return parsed if isinstance(parsed, dict) else {}


@dataclass(frozen=True)
class _Request:
    """What the record needs of a request, fixed before it is sent: the workload
    may change its arguments while the response is still being read."""

    method: str
    url: str
    attributes: dict[str, Any]
    wire_body: bytes | None
    #: A generic-wire call (ADR-0324): its response is recorded and can be served.
    generic: bool
    #: Why its response is not recorded; ``None`` for a generic-wire call.
    not_recorded: str | None


class AiohttpHook:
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
        self._original_request: Any = None
        #: (class, attribute, original) of the redirect patches.
        self._patched: list[tuple[Any, str, Any]] = []
        #: Set by :meth:`uninstall` (see ``CaptureBinding``).
        self._torn_down = False

    def is_live(self) -> bool:
        return not self._torn_down

    def install(self) -> None:
        try:
            import aiohttp
            self._torn_down = False
            self._original_request = aiohttp.ClientSession._request
            hook_self = self

            @functools.wraps(self._original_request)
            async def patched_request(
                session_self: Any, method: str, str_or_url: Any, **kwargs: Any
            ) -> Any:
                original_bound = hook_self._original_request.__get__(
                    session_self, type(session_self)
                )
                return await hook_self._wrapped_request(
                    method, str_or_url, original=original_bound, **kwargs
                )

            aiohttp.ClientSession._request = patched_request  # type: ignore[method-assign, assignment]
            self._patch_redirects(aiohttp)
        except (ImportError, AttributeError):
            pass

    def _patch_redirects(self, aiohttp: Any) -> None:
        """aiohttp follows redirects inside ``_request``: each request it sends asks
        the connector for a connection, then starts a response."""
        connect = aiohttp.BaseConnector.connect
        start = aiohttp.ClientResponse.start

        @functools.wraps(connect)
        async def noting_connect(
            connector_self: Any, req: Any, *args: Any, **kwargs: Any
        ) -> Any:
            trail = _hop_trail.get()
            if trail is not None:
                with fail_open(_LIBRARY, NETWORK_EVENTS_STREAM):
                    trail.open(str(req.method), str(req.url))
            return await connect(connector_self, req, *args, **kwargs)

        @functools.wraps(start)
        async def noting_start(response_self: Any, *args: Any, **kwargs: Any) -> Any:
            response = await start(response_self, *args, **kwargs)
            trail = _hop_trail.get()
            # A proxy tunnel's ``CONNECT`` answers before the request is sent.
            if trail is not None and getattr(response_self, "method", "") != "CONNECT":
                trail.close(
                    getattr(response, "status", None), safe_response_size(response)
                )
            return response

        for cls, attr, original, replacement in (
            (aiohttp.BaseConnector, "connect", connect, noting_connect),
            (aiohttp.ClientResponse, "start", start, noting_start),
        ):
            self._patched.append((cls, attr, original))
            setattr(cls, attr, replacement)

    def uninstall(self) -> None:
        self._torn_down = True
        while self._patched:
            cls, attr, original = self._patched.pop()
            setattr(cls, attr, original)
        if self._original_request is None:
            return
        try:
            import aiohttp
            aiohttp.ClientSession._request = self._original_request  # type: ignore[method-assign]
        except (ImportError, AttributeError):
            pass
        finally:
            self._original_request = None

    def _target_url(
        self, session: Any, str_or_url: Any, params: Any, opted_in: bool
    ) -> str | None:
        """The URL to record, or ``None`` to pass the call through. Never raises:
        a classification failure loses the record, never the user's request."""
        try:
            # ``params`` are recorded only with the opt-in. A relative URL is joined
            # to ``base_url`` at every level: without the host no call of such a
            # session is recognised.
            url = str(str_or_url)
            if opted_in:
                url = full_url(session, str_or_url, params)
            elif not url.lower().startswith(("http://", "https://", "ws://", "wss://")):
                url = full_url(session, str_or_url, None)
            return url if self._registry.is_known(url) else None
        except Exception as exc:  # noqa: BLE001 -- capture must never block the workload
            note_capture_failure(_LIBRARY, MODEL_CALLS_STREAM, exc)
            return None

    def _describe(
        self, session: Any, method: str, url: str, kwargs: dict[str, Any], opted_in: bool
    ) -> _Request:
        """Never raises: a failure here records the call without its response."""
        try:
            if not opted_in:
                return _Request(method, url, _extract_body(kwargs), None, False, _NOT_RECORDED)
            system = self._registry.gen_ai_system(url)
            readable, raw = request_body(session, kwargs)
            attributes = _json_object(raw) if readable else _extract_body(kwargs)
            why: str | None = _NOT_RECORDED
            if is_websocket(kwargs):
                why = "websocket messages are not recorded"
            elif records_body(
                system, in_sdk_call=current_sdk_call_id() is not None,
                dedicated=bedrock_surface(url, system) is not None,
            ):
                why = None if readable else (
                    "the request body cannot be read without consuming it"
                )
            return _Request(method, url, attributes, raw, why is None, why)
        except Exception as exc:  # noqa: BLE001 -- capture must never block the workload
            note_capture_failure(_LIBRARY, MODEL_CALLS_STREAM, exc)
            return _Request(method, url, {}, None, False, "the request could not be read")

    @abandonment_safe
    async def _wrapped_request(
        self,
        method: str,
        str_or_url: Any,
        original: Any = None,
        **kwargs: Any,
    ) -> Any:
        session = getattr(original, "__self__", None)
        opted_in = _bodies_opted_in(get_current_writer(self._writer))
        claimed = take_claimed_request(str(str_or_url))
        url = (
            None if claimed
            else self._target_url(session, str_or_url, kwargs.get("params"), opted_in)
        )
        if url is None:
            if original is not None:
                # ``json=`` is judged as given: serialising it is the workload's.
                unlisted = None if claimed else note_unlisted_model_call(
                    _LIBRARY, method, str(str_or_url),
                    lambda: kwargs.get("json") or kwargs.get("data"),
                )
                with _following(None), answering(unlisted) as sent:
                    sent.answer = await original(method, str_or_url, **kwargs)
                    return sent.answer
            raise RuntimeError("original _request function required")

        call_done = begin_call(MODEL_CALLS)
        request = self._describe(session, method, url, kwargs, opted_in)
        started = _now()
        t0 = time.monotonic()
        response: Any = None
        error_status: int | None = None
        refusal: Any = None
        trail = _new_trail(url)
        try:
            if original is not None:
                with _following(trail):
                    response = await original(method, str_or_url, **kwargs)
        except BaseException as exc:
            # BaseException: a cancelled task (CancelledError) or Ctrl-C never got a
            # response either; recording it as a success is review capture-runners-05.
            # Record the attempt even if the call failed, then re-raise.
            if request.generic:
                refusal = _status_refusal(session, kwargs, exc)
            error_status = refusal.status if refusal is not None else 599
            raise
        finally:
            self._record(session, request, kwargs, response, refusal, started, t0,
                         error_status)
            # Closes a hop that never answered; a hop that did is closed already.
            trail.close(error_status or getattr(response, "status", None))
            record_hop_events(_LIBRARY, trail)
            call_done()
        return response

    def _record(
        self, session: Any, request: _Request, kwargs: dict[str, Any], response: Any,
        refusal: Any, started: str, t0: float, error_status: int | None,
    ) -> None:
        """Write the model-call record and the network event. Never raises:
        the response or the transport's exception passes through unchanged.

        A generic-wire body still unread gets its model-call record when the
        workload's read ends; the network event is written now."""
        status_code = 0
        duration_ms = int((time.monotonic() - t0) * 1000)
        with fail_open(_LIBRARY, MODEL_CALLS_STREAM):
            status_code = (
                error_status
                if error_status is not None
                else getattr(response, "status", 200) if response is not None else 0
            )
            if not request.generic:
                if not self._defer_request_only(
                    request, kwargs, response, status_code, started, t0
                ):
                    self._write_record(request, status_code, started, duration_ms)
            else:
                wire = self._wire_now(session, request, kwargs, response, refusal,
                                      status_code, started, t0)
                if wire is not None:
                    self._write_record(request, status_code, started, duration_ms, wire=wire)

        # Record a NetworkEvent in the active capsule (fail-open) —
        # ADR-0209 D2.4 parity with the httpx/requests hooks.
        with fail_open(_LIBRARY, NETWORK_EVENTS_STREAM):
            _recorder = get_current_recorder()
            if _recorder is not None:
                _parsed = urlparse(request.url)
                _recorder.record_network_event(
                    method=str(request.method or "UNKNOWN"),
                    url=request.url,
                    host=_parsed.hostname or "",
                    port=_parsed.port,
                    status_code=status_code if status_code != 0 else None,
                    response_size_bytes=safe_response_size(response),
                    duration_ms=float(duration_ms),
                    library=_LIBRARY,
                    is_ai_api=_is_ai_api(request.url),
                )

    def _write_record(
        self, request: _Request, status_code: int, started: str, duration_ms: int,
        *, wire: dict[str, Any] | None = None, stream_error: BaseException | None = None,
    ) -> None:
        """One model-call record; ``wire``: ``apply_response`` keywords of a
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
            request.attributes, url=request.url,
            gen_ai_system=self._registry.gen_ai_system(request.url),
        ))
        if wire is not None:
            mark_generic(record, str(request.method or ""), request.url, request.wire_body)
            apply_wire_response(record, status=status_code, **wire)
        elif current_sdk_call_id() is None:
            # An SDK call over aiohttp has its response on the SDK's own record.
            record.setdefault("extensions", {})[RESPONSE_NOT_RECORDED_EXT] = (
                request.not_recorded
            )
        if stream_error is not None:
            mark_read_error(record, stream_error)
        get_current_writer(self._writer).append_model_call(stamp_wire_record(record))

    def _defer_request_only(
        self, request: _Request, kwargs: dict[str, Any], response: Any,
        status_code: int, started: str, t0: float,
    ) -> bool:
        """A call whose response is not kept: record it when the workload's read ends,
        so that a body that breaks is not a success. False to record now."""
        if (
            response is None or not 0 < status_code < 300
            or current_sdk_call_id() is not None or is_websocket(kwargs)
            or is_empty_body(response)
            or isinstance(getattr(response, "_body", None), (bytes, bytearray))
            or untappable_reason(response, auto_decompress=True) is not None
        ):
            return False

        def done(
            _sink: Any, _count: int, _first_ms: int | None, _complete: bool,
            error: BaseException | None = None,
        ) -> None:
            with fail_open(_LIBRARY, MODEL_CALLS_STREAM):
                self._write_record(
                    request, status_code, started, int((time.monotonic() - t0) * 1000),
                    stream_error=error,
                )

        tap_response(response, _StreamState(
            WireBodySink(not_recorded=_NOT_RECORDED), done,
            CaptureBinding.capture(self.is_live), owed=True))
        return True

    def _wire_now(
        self, session: Any, request: _Request, kwargs: dict[str, Any], response: Any,
        refusal: Any, status_code: int, started: str, t0: float,
    ) -> dict[str, Any] | None:
        """The ``apply_response`` keywords to record now, or ``None`` when the record
        is deferred to the end of the workload's read."""
        if refusal is not None:
            # ``raise_for_status``: aiohttp released the response unread, so the
            # workload got the status and headers and no body.
            return {"reason": str(refusal.message or ""), "headers": refusal.headers,
                    "sink": WireBodySink(), "streamed": False, "complete": True}
        if response is None:
            return _no_response("the request raised before a response")
        history = getattr(response, "history", ())
        if isinstance(history, tuple) and history:
            return _no_response("the request was redirected")
        reason = str(getattr(response, "reason", "") or "")
        headers = getattr(response, "headers", None)
        # Read inside the request, or a response that has no body.
        body = b"" if is_empty_body(response) else getattr(response, "_body", None)
        if isinstance(body, (bytes, bytearray)):
            sink = WireBodySink()
            sink.add(body)
            return {"reason": reason, "headers": headers, "sink": sink,
                    "streamed": False, "complete": True}
        off = recording_off_reason()
        auto = kwargs.get("auto_decompress")
        if auto is None:
            auto = getattr(session, "_auto_decompress", True)
        why = untappable_reason(response, auto_decompress=bool(auto))
        # A body that cannot be kept is still watched: the read can fail.
        if (off or why) and untappable_reason(response, auto_decompress=True) is not None:
            return _no_response(off or why)
        declared = getattr(response, "content_length", None)

        def done(
            sink: WireBodySink, _count: int, _first_ms: int | None, complete: bool,
            error: BaseException | None = None,
        ) -> None:
            with fail_open(_LIBRARY, MODEL_CALLS_STREAM):
                self._write_record(
                    request, status_code, started, int((time.monotonic() - t0) * 1000),
                    wire={
                        "reason": reason, "headers": headers, "sink": sink,
                        # No declared length, or only part was read: no
                        # ``content-length`` is computed for the served body.
                        "streamed": declared is None or not complete,
                        "complete": complete,
                        "not_recorded": read_failure_reason(error),
                    },
                    stream_error=error,
                )

        tap_response(response, _StreamState(
            WireBodySink(not_recorded=off or why), done, CaptureBinding.capture(self.is_live),
            owed=True))
        return None


def _no_response(why: str | None) -> dict[str, Any]:
    return {"reason": "", "headers": None, "sink": None, "streamed": False,
            "complete": False, "not_recorded": why}


def _status_refusal(
    session: Any, kwargs: dict[str, Any], exc: BaseException
) -> Any:
    """*exc* when it is ``raise_for_status=True`` rejecting a received response,
    else ``None``. Never raises."""
    try:
        aiohttp = sys.modules.get("aiohttp")  # loaded, if it raised this
        wanted = kwargs.get("raise_for_status")
        if wanted is None:
            wanted = getattr(session, "_raise_for_status", None)
        if (
            wanted is True and aiohttp is not None
            and isinstance(exc, aiohttp.ClientResponseError)
            and exc.status >= 400 and exc.headers is not None
        ):
            return exc
    except Exception:  # noqa: BLE001 -- the attempt is still recorded
        return None
    return None
