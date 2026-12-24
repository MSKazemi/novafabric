"""The capture-time OpenLineage emit never prints part of OPENLINEAGE_URL.

``str(exc)`` repeated pieces of the configured URL on stderr: ``http.client``
reports ``https://user:token@host`` as ``nonnumeric port: 'token@host'`` and
``urllib`` reports a URL without a scheme as ``unknown url type: '<url>'``.
Stderr of a capture is often a CI log, so the token ended up there.
"""
from __future__ import annotations

import http.client
import urllib.error
from typing import Any
from unittest.mock import patch

import pytest

from novafabric.lineage._ol_transport import (
    _http_failure_reason,
    emit_http,
    emit_if_configured,
)

_SECRET = "s3cret-token-value"
_EVENTS: list[dict[str, Any]] = [{"eventType": "START"}]


def _configure(monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    monkeypatch.setenv("OPENLINEAGE_URL", url)
    monkeypatch.delenv("OPENLINEAGE_FILE", raising=False)


def _raise(exc: BaseException) -> Any:
    def fake_urlopen(req: Any, timeout: int = 5) -> Any:
        raise exc

    return fake_urlopen


def test_userinfo_token_in_error_text_is_not_printed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _configure(monkeypatch, f"https://user:{_SECRET}@marquez.example:5000/base")
    exc = http.client.InvalidURL(f"nonnumeric port: '{_SECRET}@marquez.example'")
    with patch("novafabric.lineage._ol_transport._open", _raise(exc)):
        emit_if_configured(_EVENTS)  # must not raise
    err = capsys.readouterr().err
    assert "OpenLineage HTTP emit" in err
    assert _SECRET not in err
    assert "https://marquez.example:5000/…" in err
    assert "InvalidURL" in err


def test_url_without_scheme_is_not_echoed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Real urllib, no mock: Request() itself raises "unknown url type: '<url>'"
    # before any socket is opened.
    _configure(monkeypatch, f"{_SECRET}@marquez.example")
    emit_if_configured(_EVENTS)
    err = capsys.readouterr().err
    assert "OpenLineage HTTP emit" in err
    assert _SECRET not in err
    assert "emit to OPENLINEAGE_URL failed: ValueError" in err


def test_http_status_is_reported(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    url = f"https://marquez.example/api?key={_SECRET}"
    _configure(monkeypatch, url)
    exc = urllib.error.HTTPError(url, 401, "Unauthorized", http.client.HTTPMessage(), None)
    with patch("novafabric.lineage._ol_transport._open", _raise(exc)):
        emit_if_configured(_EVENTS)
    err = capsys.readouterr().err
    assert "HTTP 401" in err
    assert _SECRET not in err


def test_socket_error_text_is_kept() -> None:
    exc = urllib.error.URLError(ConnectionRefusedError(111, "Connection refused"))
    assert _http_failure_reason(exc) == "Connection refused"


def test_unknown_exception_reports_only_its_type() -> None:
    assert _http_failure_reason(RuntimeError(f"boom {_SECRET}")) == "RuntimeError"


def test_each_response_is_closed() -> None:
    closed: list[bool] = []

    class _Response:
        def __enter__(self) -> _Response:
            return self

        def __exit__(self, *args: object) -> None:
            closed.append(True)

    with patch("novafabric.lineage._ol_transport._open", lambda req, timeout=5: _Response()):
        emit_http([{"eventType": "START"}, {"eventType": "COMPLETE"}], "http://m:5000")
    assert closed == [True, True]
