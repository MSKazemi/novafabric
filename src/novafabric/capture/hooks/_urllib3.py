"""``urllib3`` capture hook (wire-level layer, lowest tier).

Wraps :meth:`urllib3.connectionpool.HTTPConnectionPool.urlopen` and
records every outbound request whose URL matches the active URL
registry. Sits **below** ``requests`` (and ``boto3``, transitively) in
the HTTP-stack — patching ``urllib3`` catches the long tail of clients
that bypass higher-level libraries.

Layered with `_layering.claim_higher_layer()`: when ``RequestsHook``
processes a call that internally goes through ``urllib3``, it claims
the higher layer for the duration of the call, and this hook skips
recording. Without that guard, the same call would be recorded twice.

One record per call the workload makes, as in the httpx and aiohttp hooks: a
retry or a redirect on the same pool is ``urlopen`` calling itself back, and that
nested call passes through (:func:`_own_reentry`). The record holds the final
status; a redirect it sends to another scheme, host or port also gets a network
event of its own (:mod:`._hops`). ``PoolManager`` follows redirects above
``urlopen``, one ``urlopen`` per hop, so its call is recorded when the manager
returns, not when the first ``urlopen`` does (:class:`_Chain`).

This is RFC-0001 Option C, sub-track C-3.2.

AWS Bedrock ``Converse`` / ``ConverseStream`` (``boto3`` -> botocore ->
``urllib3``): the response is recorded too (:mod:`._bedrock`, experimental).
botocore asks for ``preload_content=False`` and reads the body itself (at once for
``Converse``, as the workload iterates for ``ConverseStream``), so the hook never
reads it: that one response's ``read`` / ``read1`` / ``read_chunked`` / ``stream`` /
``close`` become methods of a subclass that return the bytes unchanged, in the
workload's own read, and copy them to a parser. The record is
written once when that read ends (exhausted, closed or garbage-collected), bound to
the capture active when the response arrived (``CaptureBinding``).
"""
from __future__ import annotations

import functools
import json
import threading
import time
import weakref
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, NamedTuple
from urllib.parse import urlparse

from novafabric.capture._ulid import new_ulid
from novafabric.capture.event_recorder import _is_ai_api, get_current_recorder, get_current_writer
from novafabric.capture.events import url_without_query
from novafabric.capture.hooks._bedrock import (
    BEDROCK_CONVERSE_STREAM_SURFACE,
    BEDROCK_REQUEST_EXT,
    INVOKE_NOT_RECORDED,
    BodySink,
    apply_response,
    bedrock_surface,
    http_error_of,
    is_invoke,
    model_path,
    recorded_headers,
    request_body,
    request_extension,
)
from novafabric.capture.hooks._fail_open import (
    MODEL_CALLS_STREAM,
    exception_text,
    fail_open,
    note_capture_failure,
)
from novafabric.capture.hooks._hops import HopTrail, record_hop_events
from novafabric.capture.hooks._layering import is_inside_higher_layer
from novafabric.capture.hooks._lifecycle import MODEL_CALLS, begin_call
from novafabric.capture.hooks._ollama import RESPONSE_NOT_RECORDED_EXT
from novafabric.capture.hooks._otel_genai import (
    REQUEST_SETTINGS_EXT,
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
    attempt_of,
    call_being_sent,
    note_unlisted_model_call,
)
from novafabric.capture.hooks._url_registry import (
    UrlRegistry,
    load_url_registry,
)
from novafabric.capture.hooks._wire_body import (
    BODY_NOT_READ,
    WireBodySink,
    mark_read_error,
)
from novafabric.capture.record_roles import current_sdk_call_id, stamp_wire_record

if TYPE_CHECKING:
    from novafabric.capture.capsule import CapsuleWriter


_LIBRARY = "urllib3"
NETWORK_EVENTS_STREAM = "network_events.jsonl"

class _Recording(NamedTuple):
    pool: Any
    trail: HopTrail


#: The ``urlopen`` call this context is recording right now.
_recording: ContextVar[_Recording | None] = ContextVar(
    "novafabric_urllib3_recording", default=None
)


@dataclass
class _Call:
    """A call being recorded: what was asked, and the hops sent since."""

    method: str
    url: str
    arguments: dict[str, Any]
    trail: HopTrail
    started: str
    t0: float
    #: Ends the call's :func:`begin_call`.
    done: Callable[[], bool]
    #: The hook that began the call, which records it.
    hook: Urllib3Hook


@dataclass
class _Chain:
    """One ``PoolManager`` request and the redirects it follows, a ``urlopen`` each."""

    manager: Any
    #: The chain's one record, begun by its first hop to a model host and written when
    #: the manager returns; ``None`` before such a hop.
    call: _Call | None = None
    #: The manager is about to send: the next ``urlopen`` is its own hop, not a
    #: request the workload makes meanwhile.
    sending: bool = True
    #: The call of the chain that was counted as missing (:mod:`._unlisted_host`).
    unlisted: UnlistedCall | None = None


_chain: ContextVar[_Chain | None] = ContextVar("novafabric_urllib3_chain", default=None)


def _enter_chain(manager: Any, kwargs: dict[str, Any]) -> _Chain:
    """The chain this ``PoolManager.urlopen`` belongs to: it calls itself back,
    with the redirect in ``retries.history``, to follow one."""
    chain = _chain.get()
    retries = kwargs.get("retries")
    if chain is not None and chain.manager is manager and getattr(retries, "history", None):
        chain.sending = True
        return chain
    return _Chain(manager)


def _take_chain_hop() -> _Chain | None:
    chain = _chain.get()
    if chain is None or not chain.sending:
        return None
    chain.sending = False
    return chain


def _send_chain_hop(
    trail: HopTrail, pool_self: Any, method: str, url_path: str,
    args: tuple[Any, ...], kwargs: dict[str, Any], original: Any,
) -> Any:
    """Send a ``PoolManager`` redirect hop of the call *trail* belongs to, and note on
    it where the hop went and how it was answered."""
    with fail_open(_LIBRARY, NETWORK_EVENTS_STREAM):
        trail.open(str(method), _build_url(pool_self, url_path))
    recording = _recording.set(_Recording(pool_self, trail))
    response: Any = None
    try:
        response = original(method, url_path, *args, **kwargs)
        return response
    finally:
        _recording.reset(recording)
        trail.close(599 if response is None else getattr(response, "status", None),
                    safe_response_size(response))


def _own_reentry(
    pool_self: Any, args: tuple[Any, ...], kwargs: dict[str, Any]
) -> _Recording | None:
    """The recorded call, when this is urllib3 retrying or redirecting it.

    urllib3 calls ``self.urlopen`` again with a ``Retry`` whose history holds the
    attempt just made. A request the workload makes in between (from its own
    ``Retry`` subclass, say) has no such history, and is recorded."""
    recording = _recording.get()
    if recording is None or recording.pool is not pool_self:
        return None
    retries = args[2] if len(args) > 2 else kwargs.get("retries")
    return recording if getattr(retries, "history", None) else None


def _is_redirect_hop(args: tuple[Any, ...], kwargs: dict[str, Any]) -> bool:
    """Whether the ``urlopen`` being sent follows a redirect: the ``Retry`` passed
    along (by ``PoolManager``, or by the pool itself) holds one in its history."""
    retries = args[2] if len(args) > 2 else kwargs.get("retries")
    history = getattr(retries, "history", None) or ()
    return any(getattr(attempt, "redirect_location", None) for attempt in history)


def _follow_redirect(
    trail: HopTrail, pool_self: Any, method: str, url_path: str,
    args: tuple[Any, ...], kwargs: dict[str, Any],
) -> None:
    """Note on *trail* the redirect a re-entry is about to send; a retry adds nothing."""
    retries = args[2] if len(args) > 2 else kwargs["retries"]
    attempt = retries.history[-1]
    if not attempt.redirect_location:
        return
    trail.close(attempt.status)
    # urllib3 refuses another host here (``HostChangedError``) and sends nothing.
    asserting = args[4] if len(args) > 4 else kwargs.get("assert_same_host", True)
    if not asserting or pool_self.is_same_host(url_path):
        trail.open(str(method), _build_url(pool_self, url_path))


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _build_url(pool_self: Any, url_path: str) -> str:
    """Reconstruct the full URL from a urllib3 pool + path.

    ``HTTPConnectionPool.urlopen`` is called with a path like ``/v1/chat/...``
    and the host/scheme live on the pool object. We need the full URL to
    match the registry.
    """
    scheme = getattr(pool_self, "scheme", "http")
    host = getattr(pool_self, "host", "")
    port = getattr(pool_self, "port", None)
    if port is not None and not (
        (scheme == "https" and port == 443) or (scheme == "http" and port == 80)
    ):
        host = f"{host}:{port}"
    if url_path.startswith(("http://", "https://")):
        # An absolute request target (a request sent through an HTTP proxy).
        return url_path
    if not url_path.startswith("/"):
        url_path = "/" + url_path
    return f"{scheme}://{host}{url_path}"


def _extract_body_from_kwargs(kwargs: dict[str, Any]) -> dict[str, Any]:
    body_raw = kwargs.get("body")
    if isinstance(body_raw, bytes):
        try:
            parsed = json.loads(body_raw)
        except Exception:
            # Not a JSON body: there are no request fields to read from it.
            return {}
        return parsed if isinstance(parsed, dict) else {}
    if isinstance(body_raw, str):
        try:
            parsed = json.loads(body_raw)
        except Exception:
            # Not a JSON body: there are no request fields to read from it.
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


#: urllib3 ``HTTPConnectionPool.urlopen`` positionals after ``method, url``, in order.
_URLOPEN_POSITIONALS = ("body", "headers")


def _named_arguments(args: tuple[Any, ...], kwargs: dict[str, Any]) -> dict[str, Any]:
    """*kwargs* plus ``body``/``headers`` given positionally, for the record only."""
    named = dict(kwargs)
    for name, value in zip(_URLOPEN_POSITIONALS, args):
        named.setdefault(name, value)
    return named


class Urllib3Hook:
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
        self._original_urlopen: Any = None
        self._original_manager_urlopen: Any = None
        self._original_make_request: Any = None
        #: Set by :meth:`uninstall` (see ``CaptureBinding``).
        self._torn_down = False

    def install(self) -> None:
        try:
            from urllib3 import connectionpool
            self._original_urlopen = connectionpool.HTTPConnectionPool.urlopen
            self._torn_down = False
            hook_self = self

            @functools.wraps(self._original_urlopen)
            def patched_urlopen(
                pool_self: Any, method: str, url: str, *args: Any, **kwargs: Any
            ) -> Any:
                # *args: urllib3 calls itself back POSITIONALLY on a retry or a
                # redirect (urlopen(method, url, body, headers, retries, …)); a
                # signature without them made every retry raise TypeError under
                # capture (review capture-runners-01).
                original_bound = hook_self._original_urlopen.__get__(
                    pool_self, type(pool_self)
                )
                return hook_self._wrapped_urlopen(
                    pool_self, method, url, *args, original=original_bound, **kwargs
                )

            connectionpool.HTTPConnectionPool.urlopen = patched_urlopen  # type: ignore[method-assign, assignment]
            self._patch_manager()
            self._patch_attempts()
        except (ImportError, AttributeError):
            pass

    def _patch_manager(self) -> None:
        from urllib3 import poolmanager

        original = poolmanager.PoolManager.urlopen
        self._original_manager_urlopen = original

        @functools.wraps(original)
        def patched_manager_urlopen(
            manager_self: Any, method: str, url: str, *args: Any, **kwargs: Any
        ) -> Any:
            chain = _enter_chain(manager_self, kwargs)
            follows = chain is _chain.get()  # the manager's own call back, for a hop
            token = _chain.set(chain)
            try:
                response = original(manager_self, method, url, *args, **kwargs)
            except BaseException as exc:
                if chain.call is not None and not follows:
                    chain.call.hook._finish_call(chain.call, None, exc)
                raise
            finally:
                _chain.reset(token)
            if chain.call is not None and not follows:
                chain.call.hook._finish_call(chain.call, response, None)
            return response

        poolmanager.PoolManager.urlopen = patched_manager_urlopen  # type: ignore[method-assign, assignment]

    def _patch_attempts(self) -> None:
        """See each attempt of a counted call: ``urlopen`` returns only the last answer.
        This is a private method: without it a retried call is judged by that answer."""
        from urllib3.connectionpool import HTTPConnectionPool
        from urllib3.exceptions import ConnectTimeoutError, NewConnectionError

        original = HTTPConnectionPool._make_request
        self._original_make_request = original

        @functools.wraps(original)
        def patched_make_request(
            pool_self: Any, conn: Any, method: str, url: str, *args: Any, **kwargs: Any
        ) -> Any:
            call = None
            with fail_open(_LIBRARY, MODEL_CALLS_STREAM):
                call = attempt_of(method, url)
                if call is not None:
                    call.attempting()
            if call is None:
                return original(pool_self, conn, method, url, *args, **kwargs)
            try:
                answer = original(pool_self, conn, method, url, *args, **kwargs)
            except (ConnectTimeoutError, NewConnectionError):
                raise  # nothing was sent
            except BaseException as exc:
                call.attempted(exc)
                raise
            with fail_open(_LIBRARY, MODEL_CALLS_STREAM):
                call.attempted(answer)
            return answer

        HTTPConnectionPool._make_request = patched_make_request  # type: ignore[method-assign, assignment]

    def is_live(self) -> bool:
        """False once :meth:`uninstall` has run (see ``CaptureBinding``)."""
        return not self._torn_down

    def uninstall(self) -> None:
        self._torn_down = True
        if self._original_urlopen is None:
            return
        try:
            from urllib3 import connectionpool
            connectionpool.HTTPConnectionPool.urlopen = self._original_urlopen  # type: ignore[method-assign]
            if self._original_manager_urlopen is not None:
                from urllib3 import poolmanager
                poolmanager.PoolManager.urlopen = self._original_manager_urlopen  # type: ignore[method-assign]
                self._original_manager_urlopen = None
            if self._original_make_request is not None:
                connectionpool.HTTPConnectionPool._make_request = (  # type: ignore[method-assign]
                    self._original_make_request
                )
                self._original_make_request = None
        except (ImportError, AttributeError):
            pass
        finally:
            self._original_urlopen = None

    def _target_url(self, pool_self: Any, url_path: Any) -> tuple[str | None, bool]:
        """The URL to record, or ``None`` to pass the call through, and whether its
        loss was counted. Never raises: a classification failure loses the record,
        never the user's request."""
        try:
            full_url = _build_url(pool_self, url_path)
            return (full_url if self._registry.is_known(full_url) else None), False
        except Exception as exc:  # noqa: BLE001 -- capture must never block the workload
            note_capture_failure(_LIBRARY, MODEL_CALLS_STREAM, exc)
            return None, True

    def _count_unlisted(
        self, pool_self: Any, method: str, url_path: str,
        args: tuple[Any, ...], kwargs: dict[str, Any], chain: _Chain | None,
    ) -> UnlistedCall | None:
        """Count a model call to a host the registry does not list, once: a retry or a
        redirect of it carries the attempts already made. Never raises."""
        with fail_open(_LIBRARY, MODEL_CALLS_STREAM):
            retries = args[2] if len(args) > 2 else kwargs.get("retries")
            url = _build_url(pool_self, url_path)
            history = getattr(retries, "history", None)
            if history:
                # The pool calls itself back while the call is being sent; the manager
                # sends the next hop after the answer to the last one.
                earlier = call_being_sent() or (chain.unlisted if chain is not None else None)
                if earlier is not None:
                    redirected = history[-1].redirect_location
                    return earlier.next_hop(url) if redirected else earlier
            call = note_unlisted_model_call(
                _LIBRARY, method, url, lambda: _named_arguments(args, kwargs).get("body"),
            )
            if chain is not None:
                chain.unlisted = call
            return call
        return None

    def _wrapped_urlopen(
        self,
        pool_self: Any,
        method: str,
        url_path: str,
        *args: Any,
        original: Any = None,
        **kwargs: Any,
    ) -> Any:
        """Pass the call through unchanged — same positionals, same keywords — and
        record it when its URL is a known model endpoint."""
        # If a higher-layer hook (e.g. requests) is already recording
        # this call, or this is urllib3 calling itself back, do not double-record.
        higher = is_inside_higher_layer()
        outer = None if higher else _own_reentry(pool_self, args, kwargs)
        if outer is not None:
            with fail_open(_LIBRARY, NETWORK_EVENTS_STREAM):
                _follow_redirect(outer.trail, pool_self, method, url_path, args, kwargs)
        if higher or outer is not None:
            if original is not None:
                return original(method, url_path, *args, **kwargs)
            raise RuntimeError("original urlopen function required")

        chain = _take_chain_hop()
        if chain is not None and chain.call is not None and original is not None:
            return _send_chain_hop(
                chain.call.trail, pool_self, method, url_path, args, kwargs, original)
        full_url, counted = self._target_url(pool_self, url_path)
        if full_url is None:
            if original is not None:
                unlisted = (
                    None if counted
                    else self._count_unlisted(
                        pool_self, method, url_path, args, kwargs, chain)
                )
                with answering(unlisted) as sent:
                    sent.answer = original(method, url_path, *args, **kwargs)
                    return sent.answer
            raise RuntimeError("original urlopen function required")

        # A server chose a redirect target: its query is not recorded (:mod:`._hops`).
        kept_url = full_url
        with fail_open(_LIBRARY, NETWORK_EVENTS_STREAM):
            if _is_redirect_hop(args, kwargs):
                kept_url = url_without_query(full_url)
        call = _Call(
            method, kept_url, _named_arguments(args, kwargs), HopTrail(full_url),
            _now(), time.monotonic(), begin_call(MODEL_CALLS), self,
        )
        if chain is not None:
            chain.call = call
        response: Any = None
        recording = _recording.set(_Recording(pool_self, call.trail))
        try:
            if original is not None:
                response = original(method, url_path, *args, **kwargs)
        except BaseException as exc:
            if chain is None:
                self._finish_call(call, None, exc)
            raise
        finally:
            _recording.reset(recording)
        if chain is None:
            self._finish_call(call, response, None)
        return response

    def _finish_call(self, call: _Call, response: Any, raised: BaseException | None) -> None:
        """Record *call* once, with the outcome the workload gets. Never raises."""
        # Any BaseException: a cancelled task (CancelledError) or Ctrl-C never got a
        # response either; recording it as a success is review capture-runners-05.
        error_status = None if raised is None else 599
        try:
            self._record(
                call.method, call.url, call.arguments, response, call.started,
                int((time.monotonic() - call.t0) * 1000), error_status, raised, call.t0)
            call.trail.close(error_status or getattr(response, "status", None),
                             safe_response_size(response))
            record_hop_events(_LIBRARY, call.trail)
        finally:
            call.done()

    def _record(
        self, method: str, full_url: str, kwargs: dict[str, Any], response: Any,
        started: str, duration_ms: int, error_status: int | None,
        raised: BaseException | None = None, t0: float | None = None,
    ) -> None:
        """Write the model-call record and the network event. Never raises:
        the response or the transport's exception passes through unchanged.

        A Bedrock Converse response whose body is still unread gets its
        model-call record when the workload's read ends
        (:meth:`_defer_bedrock_record`); the network event is written now."""
        status_code = 0
        with fail_open(_LIBRARY, MODEL_CALLS_STREAM):
            body = _extract_body_from_kwargs(kwargs)
            status_code = (
                error_status
                if error_status is not None
                else getattr(response, "status", 200) if response is not None else 0
            )
            system = self._registry.gen_ai_system(full_url)
            surface = bedrock_surface(full_url, system)
            if surface is None:
                if not self._defer_plain_record(
                    full_url, body, system, response, status_code, started, t0
                ):
                    self._write_plain(
                        full_url, body, system, status_code, started, duration_ms)
            elif not self._defer_bedrock_record(
                surface, full_url, body, response, status_code, started, t0
            ):
                self._write_bedrock(
                    surface, full_url, body, status_code, started, duration_ms,
                    headers=getattr(response, "headers", None), raised=raised,
                    sink=self._buffered_sink(surface, response, status_code),
                )

        # Record a NetworkEvent in the active capsule (fail-open) —
        # ADR-0209 D2.4 parity with the httpx/requests hooks. Reached only
        # when no higher-layer hook owns the call (see the layering guard
        # early-return in _wrapped_urlopen), so a requests-initiated urllib3
        # call is never double-recorded.
        with fail_open(_LIBRARY, NETWORK_EVENTS_STREAM):
            _recorder = get_current_recorder()
            if _recorder is not None:
                _parsed = urlparse(full_url)
                _recorder.record_network_event(
                    method=str(method or "UNKNOWN"),
                    url=full_url,
                    host=_parsed.hostname or "",
                    port=_parsed.port,
                    status_code=status_code if status_code != 0 else None,
                    response_size_bytes=safe_response_size(response),
                    duration_ms=float(duration_ms),
                    library=_LIBRARY,
                    is_ai_api=_is_ai_api(full_url),
                )

    def _envelope(self, status_code: int, started: str, duration_ms: int) -> dict[str, Any]:
        return build_record_envelope(
            model_call_id=new_ulid(),
            parent_span_id=self._parent_span_id,
            started_at=started,
            finished_at=_now(),
            duration_ms=duration_ms,
            status="success" if 0 < status_code < 300 else "error",
        )

    def _write_plain(
        self, full_url: str, body: dict[str, Any], system: str, status_code: int,
        started: str, duration_ms: int, *, stream_error: BaseException | None = None,
    ) -> None:
        record = self._envelope(status_code, started, duration_ms)
        record.update(extract_request_attributes(body, url=full_url, gen_ai_system=system))
        parsed = model_path(full_url) if system == "aws.bedrock" else None
        if parsed is not None and record.get("gen_ai.request.model") in (None, "unknown"):
            record["gen_ai.request.model"] = record["gen_ai.response.model"] = parsed[0]
        if is_invoke(full_url, system):
            record.setdefault("extensions", {})[RESPONSE_NOT_RECORDED_EXT] = INVOKE_NOT_RECORDED
        if stream_error is not None:
            mark_read_error(record, stream_error)
        get_current_writer(self._writer).append_model_call(stamp_wire_record(record))

    def _defer_plain_record(
        self, full_url: str, body: dict[str, Any], system: str, response: Any,
        status_code: int, started: str, t0: float | None,
    ) -> bool:
        """Record an unread response when the workload's read ends, so that a body
        that breaks is not recorded as a success. No byte of it is kept."""
        def write(duration_ms: int, error: BaseException | None) -> None:
            with fail_open(_LIBRARY, MODEL_CALLS_STREAM):
                self._write_plain(full_url, body, system, status_code, started,
                                  duration_ms, stream_error=error)

        return _defer_until_read(
            response, status_code, t0, write, CaptureBinding.capture(self.is_live))

    def _write_bedrock(
        self, surface: str, full_url: str, body: dict[str, Any], status_code: int,
        started: str, duration_ms: int, *, headers: Any = None,
        raised: BaseException | None = None, sink: BodySink | None = None,
        exhausted: bool = True, first_ms: int | None = None,
        read_error: BaseException | None = None,
    ) -> None:
        """A Bedrock Converse / ConverseStream record (request and response).

        ``read_error``: reading the body raised part-way; the record keeps what
        was delivered and fails (``status: error``), so replay refuses it."""
        record = self._envelope(status_code, started, duration_ms)
        record.update(extract_request_attributes(
            request_body(body, full_url), url=full_url, gen_ai_system="aws.bedrock",
        ))
        # A Converse request's settings are in BEDROCK_REQUEST_EXT, and request_body
        # leaves them out: ``{}`` here would say that none was set.
        record["extensions"].pop(REQUEST_SETTINGS_EXT, None)
        extras = request_extension(body)
        if extras is not None:
            record.setdefault("extensions", {})[BEDROCK_REQUEST_EXT] = extras
        kept_headers = recorded_headers(headers)
        if raised is not None or response_status_missing(status_code):
            # No response: the error block makes the record hold its queue position,
            # so mocked replay refuses it in order instead of serving the next call's
            # answer to it.
            apply_response(record, surface, None,
                           not_recorded="the request raised before a response")
            record["status"] = "error"
            record["error"] = {
                "type": type(raised).__name__ if raised is not None else "NoResponse",
                "message": exception_text(raised) if raised is not None else "no response",
                "traceback_ref": None,
            }
        elif status_code >= 300:
            error_body = (
                sink.body() if sink is not None and sink.not_recorded is None and exhausted
                else None
            )
            apply_response(record, surface, None, headers=kept_headers,
                           http_error=http_error_of(status_code, headers, error_body))
        elif isinstance(read_error, ResponseNotRead):
            apply_response(record, surface, None, headers=kept_headers,
                           not_recorded=BODY_NOT_READ)
            mark_read_error(record, read_error)
        elif sink is None:
            apply_response(record, surface, None, headers=kept_headers,
                           not_recorded="the response body was not read")
        else:
            json_body = surface != BEDROCK_CONVERSE_STREAM_SURFACE
            folded = sink.folded() if exhausted or not json_body else None
            why = sink.not_recorded or (
                None if folded is not None else "the response body was not read to its end"
            )
            apply_response(
                record, surface, folded, headers=kept_headers, not_recorded=why,
                complete=exhausted and folded is not None and folded.stop_reason is not None,
                first_ms=first_ms,
            )
            if read_error is not None:
                record["status"] = "error"
                record["error"] = {"type": type(read_error).__name__,
                                   "message": exception_text(read_error), "traceback_ref": None}
        get_current_writer(self._writer).append_model_call(stamp_wire_record(record))

    @staticmethod
    def _buffered_sink(surface: str, response: Any, status_code: int) -> BodySink | None:
        """A sink holding a body urllib3 already read (``preload_content=True``)."""
        if response is None:
            return None
        body = _buffered_body(response)
        if body is None:
            return None
        sink = BodySink(surface, status_code, _content_encoding(response))
        sink.feed(body)
        return sink

    def _defer_bedrock_record(
        self, surface: str, full_url: str, body: dict[str, Any], response: Any,
        status_code: int, started: str, t0: float | None,
    ) -> bool:
        """Copy an unread Bedrock body as the workload reads it; record at the end.

        True when the record is now deferred; False to record now (no response,
        a body already read, or a response whose methods cannot be shadowed)."""
        if response is None or status_code == 0 or _buffered_body(response) is not None:
            return False
        start_t = t0 if t0 is not None else time.monotonic()
        headers = getattr(response, "headers", None)
        sink = BodySink(surface, status_code, _content_encoding(response))
        first: list[int] = []

        def feed(data: Any) -> None:
            if data and not first:
                first.append(int((time.monotonic() - start_t) * 1000))
            sink.feed(data)

        def done(
            _sink: Any, _count: int, _first_ms: int | None, complete: bool,
            error: BaseException | None = None,
        ) -> None:
            with fail_open(_LIBRARY, MODEL_CALLS_STREAM):
                self._write_bedrock(
                    surface, full_url, body, status_code, started,
                    int((time.monotonic() - start_t) * 1000), headers=headers, sink=sink,
                    exhausted=complete, first_ms=first[0] if first else None,
                    read_error=error,
                )

        state = _StreamState(
            _SinkBox(sink), done, CaptureBinding.capture(self.is_live), owed=True)
        return _shadow_body_reads(response, feed, state.finish)


def response_status_missing(status_code: int) -> bool:
    return status_code == 0 or status_code == 599


def _defer_until_read(
    response: Any,
    status_code: int,
    t0: float | None,
    write: Callable[[int, BaseException | None], None],
    binding: CaptureBinding,
) -> bool:
    """Call ``write(duration_ms, read_error)`` when the read of *response* ends.

    For a record that keeps none of the body. False to record now: an SDK call's
    transport record, an error status, a body already read, or a response whose
    methods are not ours to shadow."""
    if response is None or not 0 < status_code < 300 or current_sdk_call_id() is not None:
        return False
    if _buffered_body(response) is not None or not _can_shadow(response):
        return False
    start_t = t0 if t0 is not None else time.monotonic()

    def done(
        _folded: Any, _count: int, _first_ms: int | None, _complete: bool,
        error: BaseException | None = None,
    ) -> None:
        write(int((time.monotonic() - start_t) * 1000), error)

    state = _StreamState(WireBodySink(not_recorded="not kept"), done, binding, owed=True)
    return _shadow_body_reads(response, state.add, state.finish)


class _SinkBox:
    """``_StreamState`` accumulator adapter: the sink is folded by the writer."""

    def __init__(self, sink: BodySink) -> None:
        self._sink = sink

    def add(self, item: Any) -> None:  # pragma: no cover -- items are fed directly
        pass

    def response(self) -> BodySink:
        return self._sink


def _buffered_body(response: Any) -> bytes | None:
    """The body urllib3 already read (``preload_content=True``), without I/O."""
    try:
        value = vars(response).get("_body")
    except TypeError:
        return None
    return bytes(value) if isinstance(value, (bytes, bytearray)) else None


def _content_encoding(response: Any) -> str:
    try:
        headers = getattr(response, "headers", None) or {}
        return str(headers.get("content-encoding", "") or "").strip().lower()
    except Exception:  # noqa: BLE001
        # Unreadable headers: the body is treated as not encoded.
        return ""


#: The ``HTTPResponse`` methods through which a body can be read, copied from the
#: one response instance a call returned.
_SHADOWED = ("read", "read1", "read_chunked", "stream", "close")


def _can_shadow(response: Any) -> bool:
    """Asked before a ``_StreamState`` is made: one that is never finished would
    leave its capture reading as incomplete. An object with no read method has no
    read to wait for, and a method patched on the instance is left alone."""
    if not any(hasattr(type(response), name) for name in _SHADOWED[:-1]):
        return False
    try:
        return not any(name in vars(response) for name in (*_SHADOWED, _TAP))
    except TypeError:
        return False


#: The instance attribute of a response whose reads are copied.
_TAP = "_novafabric_reads"


class _Reads:
    """What one response's copying methods report to. Holds no reference to it."""

    def __init__(
        self, feed: Callable[[Any], None], finish: Callable[..., None],
        decoding: Callable[[bool], None] | None,
    ) -> None:
        self._feed = feed
        self._finish = finish
        self._decoding = decoding
        self.readers: list[int] = []  # the threads inside a read of this body
        self.streams: list[int] = []  # the threads whose ``stream()`` is fetching a chunk

    def end(self, exc: BaseException | None = None, *, exhausted: bool = False) -> None:
        try:
            self._finish(complete=exhausted, error=exc)
        except Exception:  # noqa: BLE001 -- capture must never fail the workload
            pass

    def copy(self, data: Any) -> None:
        try:
            self._feed(data)
        except Exception:  # noqa: BLE001
            # Nothing from the copy may raise into the workload's own read of the body.
            pass

    def mode(
        self, response: Any, args: tuple[Any, ...], kwargs: dict[str, Any], at: int = 1
    ) -> None:
        if self._decoding is None:
            return
        try:
            flag = args[at] if len(args) > at else kwargs.get("decode_content")
            self._decoding(
                bool(getattr(response, "decode_content", False) if flag is None else flag))
        except Exception:  # noqa: BLE001 -- capture must never fail the workload
            pass

    def reading(self, call: Callable[[], Any]) -> Any:
        self.readers.append(threading.get_ident())
        try:
            return call()
        except Exception as exc:
            self.end(exc)
            raise
        except BaseException:
            self.end()
            raise
        finally:
            self.readers.remove(threading.get_ident())


def _amount(args: tuple[Any, ...], kwargs: dict[str, Any]) -> Any:
    return args[0] if args else kwargs.get("amt")


def _delivered_all(response: Any) -> bool:
    """Whether a reply of known length has handed out all of it. The read that takes the
    last byte closes the connection's file, so ``while not raw.isclosed()`` never makes
    the empty read that otherwise marks the end."""
    try:
        decoder = getattr(response, "_decoder", None)
        return (
            getattr(response, "length_remaining", None) == 0
            # urllib3 2 can still hold decoded bytes of a compressed body.
            and not len(getattr(response, "_decoded_buffer", b""))
            and not getattr(decoder, "has_unconsumed_tail", False)
        )
    except Exception:  # noqa: BLE001 -- capture must never fail the workload
        return False


def _ends_here(response: Any, reads: _Reads) -> bool:
    """Whether a direct read was the last one. A read inside ``stream()`` is not asked:
    its chunk has yet to reach the caller, who may stop before using all of it."""
    return threading.get_ident() not in reads.streams and _delivered_all(response)


@functools.lru_cache(maxsize=16)
def _copying_class(base: type) -> type:
    """*base* with body-reading methods that report to the instance's ``_Reads``.

    A subclass and not functions stored on the instance: a method looked up on the
    instance's class keeps the response alive for the call, so
    ``pool.urlopen(...).read()`` still works. A function holding the response weakly
    lost it there, and one holding it strongly would be a reference cycle."""

    def read(self: Any, *args: Any, **kwargs: Any) -> Any:
        reads: _Reads = vars(self)[_TAP]
        data = reads.reading(lambda: base.read(self, *args, **kwargs))  # type: ignore[attr-defined]
        reads.mode(self, args, kwargs)
        reads.copy(data)
        amt = _amount(args, kwargs)
        if amt is None or (amt != 0 and not data) or _ends_here(self, reads):
            reads.end(exhausted=True)
        return data

    def read1(self: Any, *args: Any, **kwargs: Any) -> Any:
        reads: _Reads = vars(self)[_TAP]
        data = reads.reading(lambda: base.read1(self, *args, **kwargs))  # type: ignore[attr-defined]
        reads.mode(self, args, kwargs)
        reads.copy(data)
        if (not data and _amount(args, kwargs) != 0) or _ends_here(self, reads):
            reads.end(exhausted=True)
        return data

    def read_chunked(self: Any, *args: Any, **kwargs: Any) -> Iterator[Any]:
        reads: _Reads = vars(self)[_TAP]
        chunks = base.read_chunked(self, *args, **kwargs)  # type: ignore[attr-defined]
        done = object()
        while (chunk := reads.reading(lambda: next(chunks, done))) is not done:
            reads.mode(self, args, kwargs)
            reads.copy(chunk)
            yield chunk
        reads.end(exhausted=True)

    def stream(self: Any, *args: Any, **kwargs: Any) -> Iterator[Any]:
        reads: _Reads = vars(self)[_TAP]
        chunks = base.stream(self, *args, **kwargs)  # type: ignore[attr-defined]
        done = object()
        while True:
            reads.streams.append(threading.get_ident())
            try:
                chunk = next(chunks, done)
            finally:
                reads.streams.remove(threading.get_ident())
            if chunk is done:
                break
            yield chunk
        reads.end(exhausted=True)

    def close(self: Any) -> Any:
        # urllib3 closes a response from inside a read that fails, before the
        # exception reaches the caller: that read's outcome ends the record then.
        reads: _Reads = vars(self)[_TAP]
        if threading.get_ident() not in reads.readers:
            # ``io.IOBase`` closes a response nobody holds any more, and says so.
            reads.end(ResponseNotRead() if getattr(self, "_finalizing", False) else None)
        return base.close(self)  # type: ignore[attr-defined]

    methods = {"read": read, "read1": read1, "read_chunked": read_chunked,
               "stream": stream, "close": close}
    namespace: dict[str, Any] = {
        name: method for name, method in methods.items() if hasattr(base, name)
    }
    namespace.update(__slots__=(), __module__=base.__module__, __qualname__=base.__qualname__)
    return type(base)(base.__name__, (base,), namespace)


def _shadow_body_reads(
    response: Any,
    feed: Callable[[Any], None],
    finish: Callable[..., None],
    *,
    decoding: Callable[[bool], None] | None = None,
) -> bool:
    """Copy what *response*'s body-reading methods return.

    The instance's class becomes a subclass (:func:`_copying_class`) whose methods
    call the original's own (so behaviour, return values and exceptions are
    unchanged), copy the bytes returned to *feed*, and call
    ``finish(complete=…, error=…)`` once the body is exhausted, the read raised, or
    the response is closed or collected. Nothing is read ahead. *decoding* is told,
    before each copy, whether urllib3 decoded the ``content-encoding`` of those
    bytes. False when the instance cannot take this (nothing is changed then)."""
    try:
        attributes = vars(response)
        if any(name in attributes for name in (*_SHADOWED, _TAP)):
            return False  # already copied (or patched by someone else): leave it
        reads = _Reads(feed, finish, decoding)
        kind: type = type(response)
        copying = _copying_class(kind)
        attributes[_TAP] = reads
        response.__class__ = copying
        # Not at exit: a response still held then was not read (``end_open_reads``).
        weakref.finalize(response, reads.end, ResponseNotRead()).atexit = False
    except Exception:  # noqa: BLE001 -- an object that takes no copy is left as it is
        getattr(response, "__dict__", {}).pop(_TAP, None)
        return False
    return True
