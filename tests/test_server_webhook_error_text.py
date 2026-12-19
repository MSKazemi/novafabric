"""What a failed webhook delivery records: no URL secrets, no remote text, bounded.

``last_error`` is served by the deliveries route and copied into the audit log.
A webhook URL may carry a token in its userinfo, path or query, and the remote
end chooses the reason phrase, the ``Location`` header and the bytes of a broken
reply.
"""

from __future__ import annotations

import time
from pathlib import Path

import httpx
import pytest

from novafabric.events.model import EventType, LifecycleEvent, Subject, SubjectKind
from novafabric.events.sinks import MAX_ERROR_CHARS, WebhookSink
from novafabric.server import webhooks as store
from novafabric.server.webhook_dispatch import DispatchConfig, WebhookDispatcher

_PASSWORD = "PWSECRETXXXX"
_TOKEN = "QUERYSECRETXXXX"
_PATH = "PATHSECRETXXXX"
_REMOTE = "REMOTETEXTXXXX"
_URL = f"http://bot:{_PASSWORD}@hooks.invalid/{_PATH}?token={_TOKEN}"


def _assert_no_secrets(text: str) -> None:
    for secret in (_PASSWORD, _TOKEN, _PATH):
        assert secret not in text


@pytest.mark.parametrize("url", [_URL, _URL.replace("http://", "ftp://")])
def test_url_refusals_name_the_host_only(url: str) -> None:
    for check in (store.validate_url, store.resolve_delivery_target):
        with pytest.raises(store.InvalidWebhookUrlError) as info:
            check(url)
        _assert_no_secrets(str(info.value))
        assert "hooks.invalid" in str(info.value)


def test_a_refused_delivery_keeps_url_secrets_out_of_the_row_and_the_audit_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    audit = tmp_path / "audit.jsonl"
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(audit))
    db = tmp_path / "registry.db"
    # Registered while the opt-out was on; delivered after it was turned off.
    _, record = store.create_webhook(
        _URL, actor="test", db_path=db, allow_insecure_url=True, allow_internal_targets=True
    )
    audit.write_text("")  # the create entry records the URL as configured
    dispatcher = WebhookDispatcher(
        db_path=db, config=DispatchConfig(schedule_s=(0.0,) * 5, max_attempts=1)
    )
    dispatcher.start()
    try:
        dispatcher.enqueue_event(
            LifecycleEvent(
                type=EventType.CAPSULE_CREATED,
                subject=Subject(kind=SubjectKind.CAPSULE, ref="run-abc"),
                payload={},
            )
        )
        rows: list[dict[str, object]] = []
        deadline = time.monotonic() + 8.0
        while not rows and time.monotonic() < deadline:
            rows = [
                row
                for row in store.list_deliveries(record["hook_id"], db_path=db)
                if row["status"] == "failed"
            ]
            time.sleep(0.02)
    finally:
        dispatcher.stop()
    last_error = str(rows[0]["last_error"])
    assert "hooks.invalid" in last_error
    _assert_no_secrets(last_error)
    assert len(last_error) <= MAX_ERROR_CHARS
    _assert_no_secrets(audit.read_text())


def _deliver(handler: httpx.MockTransport) -> str:
    sink = WebhookSink(
        "https://hooks.invalid/hook", transport=handler, max_retries=0, backoff_s=0.0
    )
    result = sink.deliver({})
    assert result.ok is False and result.error is not None
    return result.error


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(302, headers={"Location": f"https://else.invalid/?next={_REMOTE}"}),
        httpx.Response(500, extensions={"reason_phrase": _REMOTE.encode()}, text=_REMOTE),
    ],
    ids=["redirect-location", "reason-phrase-and-body"],
)
def test_a_refusing_receiver_cannot_write_into_the_error(response: httpx.Response) -> None:
    error = _deliver(httpx.MockTransport(lambda _request: response))
    assert _REMOTE not in error
    assert str(response.status_code) in error and "hooks.invalid" in error


def test_a_broken_reply_is_not_quoted() -> None:
    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.RemoteProtocolError(f"illegal status line: {_REMOTE}", request=request)

    error = _deliver(httpx.MockTransport(broken))
    assert _REMOTE not in error
    assert "RemoteProtocolError" in error and "hooks.invalid" in error


def test_the_error_is_bounded() -> None:
    def long_failure(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("x" * 10_000, request=request)

    assert len(_deliver(httpx.MockTransport(long_failure))) == MAX_ERROR_CHARS
