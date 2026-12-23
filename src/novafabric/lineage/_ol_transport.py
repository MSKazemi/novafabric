from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any


def _open(request: Any, timeout: float) -> Any:
    """``urlopen`` that follows no redirect.

    urllib re-issues a redirected POST (301/302/303) as a GET without a body, so
    the event was dropped and the 200 that answered the GET read as delivered.
    """
    import urllib.request

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args: Any, **kwargs: Any) -> None:
            return None  # the 3xx is then raised as an HTTPError

    return urllib.request.build_opener(_NoRedirect).open(request, timeout=timeout)


def emit_http(events: list[dict[str, Any]], url: str) -> None:
    """POST each event; any answer that is not 2xx, a redirect included, raises."""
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
        with _open(req, timeout=5):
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

    if isinstance(exc, urllib.error.HTTPError):
        return f"HTTP {exc.code}"
    if isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, OSError):
        return exc.reason.strerror or type(exc.reason).__name__
    if isinstance(exc, OSError) and exc.strerror:
        return exc.strerror
    return type(exc).__name__


def emit_if_configured(events: list[dict[str, Any]]) -> None:
    url = os.environ.get("OPENLINEAGE_URL", "")
    file_path = os.environ.get("OPENLINEAGE_FILE", "")
    if not url and not file_path:
        return
    if url:
        try:
            emit_http(events, url)
        except Exception as exc:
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
            return
        try:
            emit_file(events, file_path)
        except SealedCapsuleError as exc:
            say_skipped(str(exc))  # nobody asked for this write by name
        except Exception as exc:
            print(f"[novafabric] OpenLineage file emit failed: {exc}", file=sys.stderr)
