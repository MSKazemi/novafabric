from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

#: Total wall-clock seconds one POST may take.
HTTP_DEADLINE_S = 5.0
#: The same for a later send of a run whose earlier send already ran out of time:
#: still enough for an endpoint that has recovered, without a second full wait.
HTTP_DEADLINE_AFTER_TIMEOUT_S = 1.0


class DeadlineExceededError(TimeoutError):
    """A POST got no complete answer in time. The endpoint may still have the event."""


def _open(request: Any, timeout: float) -> Any:
    """``urlopen`` under a total deadline of *timeout* seconds, following no redirect.

    ``urlopen(timeout=)`` alone bounds each socket operation, not the request, so
    an endpoint that trickles its answer held the caller, and with it the workload
    of a capture, indefinitely. See :mod:`novafabric._socket_deadline` for what the
    deadline does not bound. The response is returned with its headers read; its
    body is not covered and is not read.
    """
    import urllib.error

    from novafabric._socket_deadline import deadline_opener, deadline_sockets

    exceeded = f"no answer within the {timeout:g}s deadline"
    with deadline_sockets(timeout) as sockets:
        try:
            response = deadline_opener(sockets).open(request, timeout=timeout)
        except Exception as exc:
            # A silent endpoint trips the socket timeout at about the same moment
            # as the watchdog; either one is the same outcome.
            cause = exc.reason if isinstance(exc, urllib.error.URLError) else exc
            if sockets.expired or isinstance(cause, TimeoutError):
                raise DeadlineExceededError(exceeded) from None
            raise
    if sockets.expired:  # headers cut off mid-way still parse, as fewer headers
        response.close()
        raise DeadlineExceededError(exceeded)
    return response


def emit_http(
    events: list[dict[str, Any]], url: str, deadline_s: float = HTTP_DEADLINE_S
) -> None:
    """POST each event, each within *deadline_s* seconds in total.

    Any answer that is not 2xx, a redirect included, raises, and so does a missed
    deadline (:class:`DeadlineExceededError`); later events are then not sent.
    """
    import urllib.request

    endpoint = url.rstrip("/") + "/api/v1/lineage"
    for event in events:
        body = json.dumps(event, ensure_ascii=False).encode()
        req = urllib.request.Request(
            endpoint,
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with _open(req, timeout=deadline_s):
            pass  # close each response: one open socket per event otherwise


def emit_file(events: list[dict[str, Any]], path: str | Path) -> None:
    from novafabric.capsule._manifest_write import check_export_target  # noqa: PLC0415
    from novafabric.capture._line_append import append_to_log  # noqa: PLC0415

    check_export_target(path)
    lines = "".join(json.dumps(event, ensure_ascii=False) + "\n" for event in events)
    append_to_log(path, lines.encode("utf-8"))


def emit_to(events: list[dict[str, Any]], target: str) -> None:
    if target == "-":
        for event in events:
            sys.stdout.write(json.dumps(event, ensure_ascii=False) + "\n")
        sys.stdout.flush()
    elif target.startswith("http://") or target.startswith("https://"):
        emit_http(events, target)
    else:
        emit_file(events, target)


def is_configured() -> bool:
    """Return True if any OpenLineage transport is configured.

    Cheap env-var check intended for hot-path callers that want to skip
    constructing OpenLineage events entirely when no transport is set.
    Mirrors the env-var check inside :func:`emit_if_configured`.
    """
    return bool(
        os.environ.get("OPENLINEAGE_URL", "")
        or os.environ.get("OPENLINEAGE_FILE", "")
    )


def _http_failure_reason(exc: BaseException) -> str:
    """Why an HTTP emit failed, in words that never repeat the URL.

    ``str(exc)`` can carry part of ``OPENLINEAGE_URL``: ``http.client`` reports
    ``https://user:token@host`` as ``nonnumeric port: 'token@host'``, and
    ``urllib`` reports a URL without a scheme as ``unknown url type: '<url>'``.
    Only the HTTP status, the socket error text, or the exception type is kept.
    """
    import urllib.error

    if isinstance(exc, DeadlineExceededError):
        return str(exc)  # our own words
    if isinstance(exc, urllib.error.HTTPError):
        return f"HTTP {exc.code}"
    if isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, OSError):
        return exc.reason.strerror or type(exc.reason).__name__
    if isinstance(exc, OSError) and exc.strerror:
        return exc.strerror
    return type(exc).__name__


def emit_if_configured(
    events: list[dict[str, Any]], *, deadline_s: float = HTTP_DEADLINE_S
) -> bool:
    """Send *events* to the transports named in the environment. Never raises for a send.

    Returns ``True`` when the HTTP send ran out of time, so that a caller with more
    to send can pass :data:`HTTP_DEADLINE_AFTER_TIMEOUT_S` for it.
    """
    timed_out = False
    url = os.environ.get("OPENLINEAGE_URL", "")
    file_path = os.environ.get("OPENLINEAGE_FILE", "")
    if not url and not file_path:
        return False
    if url:
        try:
            emit_http(events, url, deadline_s)
        except Exception as exc:
            timed_out = isinstance(exc, DeadlineExceededError)
            from novafabric.events.hygiene import redact_url

            shown = redact_url(url)
            if shown.startswith("<"):  # no scheme or host to show
                shown = "OPENLINEAGE_URL"
            print(
                f"[novafabric] OpenLineage HTTP emit to {shown} failed: "
                f"{_http_failure_reason(exc)}",
                file=sys.stderr,
            )
    if file_path:
        from novafabric.capsule._manifest_write import (  # noqa: PLC0415
            SealedCapsuleError,
            say_skipped,
            sealed_capsule_containing,
        )

        # A log nobody named for this run: no new file is added to a sealed capsule
        # either, where ``emit_file`` would write one for a caller who asked for it.
        if sealed_capsule_containing(Path(file_path)) is not None:
            say_skipped(f"OPENLINEAGE_FILE {file_path} is in a sealed capsule. "
                        "Nothing was written.")
            return timed_out
        try:
            emit_file(events, file_path)
        except SealedCapsuleError as exc:
            say_skipped(str(exc))  # nobody asked for this write by name
        except Exception as exc:
            print(f"[novafabric] OpenLineage file emit failed: {exc}", file=sys.stderr)
    return timed_out
