"""Count model calls made through ``urllib.request``, which no hook records.

This is **not** a capture hook for urllib: nothing about the request or the
response is stored. A ``POST`` to a URL-registry model host, or a model call to any
other host (:mod:`._unlisted_host`), is counted as a
dropped ``model-calls.jsonl`` record, so ``capture-health.json``, the
replayability summary and ``nova capture`` say a call is missing instead of
reading as complete.

:meth:`urllib.request.AbstractHTTPHandler.do_open` is the one funnel of
``urlopen`` and ``build_opener`` for http and https. ``http.client`` used
directly is not seen.
"""
from __future__ import annotations

import functools
import urllib.request
from typing import TYPE_CHECKING, Any

from novafabric.capture.event_recorder import get_current_recorder
from novafabric.capture.hooks._fail_open import (
    MODEL_CALLS_STREAM,
    fail_open,
)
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
from novafabric.capture.record_roles import current_sdk_call_id

if TYPE_CHECKING:
    from novafabric.capture.capsule import CapsuleWriter

_LIBRARY = "urllib"


class UrllibHook:
    def __init__(
        self,
        writer: "CapsuleWriter",
        parent_span_id: str,
        *,
        registry: UrlRegistry | None = None,
    ) -> None:
        self._registry = registry if registry is not None else load_url_registry()
        self._original_do_open: Any = None
        self._original_redirect: Any = None

    def install(self) -> None:
        original = urllib.request.AbstractHTTPHandler.do_open
        self._original_do_open = original
        hook_self = self

        @functools.wraps(original)
        def patched_do_open(
            handler: Any, http_class: Any, req: Any, **http_conn_args: Any
        ) -> Any:
            with answering(hook_self._count(req)) as sent:
                sent.answer = original(handler, http_class, req, **http_conn_args)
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

    def _count(self, req: Any) -> UnlistedCall | None:
        """Count *req* if it is a model call nothing else records; the call when it went
        to a host the registry does not list. Never raises."""
        with fail_open(_LIBRARY, MODEL_CALLS_STREAM):
            earlier = take_hop(req, req.full_url)
            if earlier is not None:
                return earlier
            # Inside an SDK call scope the SDK hook writes the record (ADR-0305).
            if current_sdk_call_id() is not None or req.get_method() != "POST":
                return None
            if not self._registry.is_known(req.full_url):
                call = note_unlisted_model_call(
                    _LIBRARY, "POST", req.full_url, lambda: req.data
                )
                remember_call(req, call)
                return call
            recorder = get_current_recorder()
            if recorder is not None:
                recorder.note_drop(MODEL_CALLS_STREAM)
        return None
