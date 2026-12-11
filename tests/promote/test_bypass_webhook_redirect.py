"""A bypass webhook that answers with a redirect is a failed delivery, never "delivered".

``urllib`` follows a 301/302/303 answer to a POST with a GET that carries no body,
so a webhook URL that redirected (``http://`` moved to ``https://``) received no
event while ``seal.bypass.notify`` recorded ``outcome: delivered``.
"""

from __future__ import annotations

import http.server
import json
import threading

import pytest

from novafabric.audit import AuditLog, resolve_audit_log_path
from novafabric.promote.bypass_notify import (
    OUTCOME_DELIVERED,
    OUTCOME_FAILED,
    BypassEvent,
    BypassNotifyError,
    WebhookBypassNotifier,
    dispatch_bypass_event,
)


def _event() -> BypassEvent:
    return BypassEvent(
        event_type="bypass_created",
        capsule_id="cap-redirect-001",
        bypass_uuid="bbbbbbbb-0000-0000-0000-000000000001",
        valid_until="2099-01-01T00:00:00+00:00",
    )


class _Recorder:
    """A local HTTP server answering ``/hook`` with *status*; records every request."""

    def __init__(self, status: int) -> None:
        self.status = status
        self.requests: list[tuple[str, str, bytes]] = []
        recorder = self

        class _Handler(http.server.BaseHTTPRequestHandler):
            def _record(self) -> None:
                length = int(self.headers.get("Content-Length", 0) or 0)
                body = self.rfile.read(length) if length else b""
                recorder.requests.append((self.command, self.path, body))
                if self.path == "/hook" and 300 <= recorder.status < 400:
                    self.send_response(recorder.status)
                    # A token in the Location must never reach a log or the audit.
                    self.send_header("Location", "/moved?token=SECRET-LOCATION-TOKEN")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(recorder.status if self.path == "/hook" else 200)
                self.send_header("Content-Length", "0")
                self.end_headers()

            do_GET = _record  # noqa: N815
            do_POST = _record  # noqa: N815

            def log_message(self, fmt: str, *args: object) -> None:
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/hook"
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> _Recorder:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.server.shutdown()
        self.server.server_close()
        self._thread.join(timeout=5)


@pytest.mark.parametrize("status", [301, 302, 303])
def test_a_redirected_post_is_a_failure_and_is_not_followed(status: int) -> None:
    with _Recorder(status) as rec:
        notifier = WebhookBypassNotifier(rec.url, timeout_s=3.0)
        with pytest.raises(BypassNotifyError) as excinfo:
            notifier.notify(_event())

    message = str(excinfo.value)
    assert f"HTTP {status}" in message
    assert "redirect, not followed" in message
    assert "SECRET-LOCATION-TOKEN" not in message
    assert excinfo.value.failed_channels == [
        f"webhook:http://127.0.0.1:{rec.server.server_address[1]}"
    ]
    # Exactly the one POST: no body-less GET was sent to the new location.
    assert [(method, path) for method, path, _ in rec.requests] == [("POST", "/hook")]
    assert json.loads(rec.requests[0][2])["capsule_id"] == "cap-redirect-001"


def test_a_307_redirect_is_also_a_failure() -> None:
    with _Recorder(307) as rec:
        with pytest.raises(BypassNotifyError) as excinfo:
            WebhookBypassNotifier(rec.url, timeout_s=3.0).notify(_event())
    assert "HTTP 307 redirect, not followed" in str(excinfo.value)
    assert len(rec.requests) == 1


def test_dispatch_audits_a_redirect_as_failed_not_delivered() -> None:
    with _Recorder(302) as rec:
        outcome = dispatch_bypass_event(WebhookBypassNotifier(rec.url, timeout_s=3.0), _event())
    assert outcome == OUTCOME_FAILED

    entries = [
        e for e in AuditLog(resolve_audit_log_path()).select(("seal.bypass.notify",))
        if isinstance(e.get("details"), dict)
        and e["details"].get("bypass_uuid") == "bbbbbbbb-0000-0000-0000-000000000001"
    ]
    assert entries, "dispatch must append a seal.bypass.notify entry"
    details = entries[-1]["details"]
    assert details["outcome"] == OUTCOME_FAILED
    assert "SECRET-LOCATION-TOKEN" not in json.dumps(details)


def test_a_2xx_answer_is_still_delivered() -> None:
    with _Recorder(204) as rec:
        outcome = dispatch_bypass_event(WebhookBypassNotifier(rec.url, timeout_s=3.0), _event())
    assert outcome == OUTCOME_DELIVERED
    assert [(method, path) for method, path, _ in rec.requests] == [("POST", "/hook")]


def test_an_error_status_keeps_its_plain_message() -> None:
    with _Recorder(500) as rec:
        with pytest.raises(BypassNotifyError) as excinfo:
            WebhookBypassNotifier(rec.url, timeout_s=3.0).notify(_event())
    assert str(excinfo.value).endswith("HTTP 500")
    assert "redirect" not in str(excinfo.value)


def test_the_audit_log_written_here_is_the_hermetic_one() -> None:
    """Guard: the dispatch tests above never append to the live audit log."""
    assert "hermetic" in str(resolve_audit_log_path())
