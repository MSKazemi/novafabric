"""What a failed webhook delivery records: no URL secrets, no remote text, bounded.

``last_error`` is served by the deliveries route and copied into the audit log.
A webhook URL may carry a token in its userinfo, path or query, and the remote
end chooses the reason phrase, the ``Location`` header and the bytes of a broken
reply.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path

import httpx
import pytest

from novafabric.events.hygiene import sanitize_stored_error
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


def _dispatch_one(db: Path, hook_id: str, **config: object) -> dict[str, object]:
    """Send one event and return the delivery row once it is ``failed``."""
    dispatcher = WebhookDispatcher(
        db_path=db,
        config=DispatchConfig(schedule_s=(0.0,) * 5, max_attempts=1, **config),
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
                for row in store.list_deliveries(hook_id, db_path=db)
                if row["status"] == "failed"
            ]
            time.sleep(0.02)
    finally:
        dispatcher.stop()
    assert rows, "the delivery was never recorded as failed"
    return rows[0]


@pytest.fixture
def audit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "audit.jsonl"
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(path))
    return path


def _hook(db: Path, url: str = _URL) -> str:
    _, record = store.create_webhook(
        url, actor="test", db_path=db, allow_insecure_url=True, allow_internal_targets=True
    )
    return str(record["hook_id"])


def test_creating_a_webhook_logs_the_host_only(
    tmp_path: Path, audit: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger=store.__name__):
        hook_id = _hook(tmp_path / "registry.db")
    assert f"Created webhook {hook_id} -> http://hooks.invalid" in caplog.text
    _assert_no_secrets(caplog.text)


def test_a_refused_delivery_keeps_url_secrets_out_of_the_row_and_the_audit_log(
    tmp_path: Path, audit: Path
) -> None:
    db = tmp_path / "registry.db"
    # Registered while the opt-out was on; delivered after it was turned off.
    row = _dispatch_one(db, _hook(db))
    last_error = str(row["last_error"])
    assert "hooks.invalid" in last_error
    _assert_no_secrets(last_error)
    assert len(last_error) <= MAX_ERROR_CHARS
    _assert_no_secrets(audit.read_text())


@pytest.mark.parametrize(
    "url",
    [
        "https://host.invalid:abc/x",
        "https://host.invalid:99999/x",
        f"https://bot:{_PASSWORD}/x@host.invalid/",
        "http://[broken/x",
    ],
)
def test_a_url_with_a_bad_port_or_host_is_refused(url: str) -> None:
    with pytest.raises(store.InvalidWebhookUrlError) as info:
        store.validate_url(url, allow_internal_targets=True)
    _assert_no_secrets(str(info.value))
    assert info.value.__suppress_context__  # the parser's text quotes the URL


def test_a_stored_bad_port_url_fails_its_delivery(
    tmp_path: Path, audit: Path, caplog: pytest.LogCaptureFixture
) -> None:
    db = tmp_path / "registry.db"
    hook_id = _hook(db, "https://hooks.invalid/x")
    conn = store._get_conn(db)
    conn.execute(
        "UPDATE webhooks SET url = ? WHERE hook_id = ?",
        (f"https://bot:{_PASSWORD}/x@hooks.invalid/", hook_id),
    )
    conn.commit()
    conn.close()
    with caplog.at_level(logging.DEBUG):
        row = _dispatch_one(db, hook_id)
    assert row["last_error"]
    _assert_no_secrets(str(row["last_error"]) + caplog.text + audit.read_text())


@pytest.mark.parametrize("step", ["load_secret", "resolve_delivery_target", "sign_delivery"])
def test_any_delivery_exception_fails_the_row_without_its_text(
    step: str,
    tmp_path: Path,
    audit: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    db = tmp_path / "registry.db"
    hook_id = _hook(db)
    audit.write_text("")

    def boom(*_args: object, **_kwargs: object) -> None:
        raise ValueError(f"cannot use {_URL}")

    monkeypatch.setattr(store, step, boom)
    with caplog.at_level(logging.DEBUG):
        row = _dispatch_one(db, hook_id, allow_insecure_url=True, allow_internal_targets=True)
    assert "ValueError" in str(row["last_error"])
    _assert_no_secrets(str(row["last_error"]) + caplog.text + audit.read_text())


def test_the_http_client_does_not_log_the_url(caplog: pytest.LogCaptureFixture) -> None:
    sink = WebhookSink(
        f"https://bot:{_PASSWORD}@hooks.invalid/{_PATH}?token={_TOKEN}",
        transport=httpx.MockTransport(lambda _request: httpx.Response(200)),
    )
    with caplog.at_level(logging.DEBUG):
        assert sink.deliver({}).ok
        _assert_no_secrets(caplog.text)
        # Only webhook deliveries are kept out of the client's log.
        transport = httpx.MockTransport(lambda _request: httpx.Response(200))
        with httpx.Client(transport=transport) as client:
            client.get("https://other.invalid/still-logged")
    assert "still-logged" in caplog.text


_OLD_ERRORS = {
    "refusal": f"http:// is only allowed for loopback hosts, got '{_URL}' (set x to override)",
    "refusal-no-scheme": f"webhook url must be an absolute http(s) URL, got 'bot:{_PASSWORD}@h'",
    "refusal-with-space": f"webhook url must be ..., got 'ftp://h.invalid/a b?t={_TOKEN}'",
    "status": (
        f"Client error '401 {_REMOTE}' for url '{_URL}'\n"
        "For more information check: https://developer.mozilla.org/"
    ),
    "redirect": (
        f"Redirect response '302 Found' for url 'https://hooks.invalid/x'\n"
        f"Redirect location: '/login?next={_REMOTE}'"
    ),
    "status-line": f"illegal status line: bytearray(b'{_REMOTE}')",
    "header": f"Illegal header value b'{_REMOTE}'",
    "location": f"Invalid URL in location header: {_REMOTE}.",
    "proxy": f"407 {_REMOTE}",
    "bare-url": f"cannot connect to {_URL}",
}


@pytest.mark.parametrize("old", list(_OLD_ERRORS.values()), ids=list(_OLD_ERRORS))
def test_a_row_stored_earlier_is_cleaned_on_read(old: str, tmp_path: Path, audit: Path) -> None:
    db = tmp_path / "registry.db"
    delivery_id = store.insert_delivery(
        _hook(db), event_id="evt-1", event_type="capsule.created", payload="{}", db_path=db
    )
    store.record_attempt(
        delivery_id,
        status="failed",
        status_code=None,
        error=old,
        next_attempt_at=None,
        db_path=db,
    )
    row = store.get_delivery(delivery_id, db_path=db)
    listed = store.list_deliveries(row["hook_id"], db_path=db)[0]
    for shown in (row["last_error"], listed["last_error"]):
        assert shown
        _assert_no_secrets(shown)
        assert _REMOTE not in shown


@pytest.mark.parametrize(
    "text",
    [
        "HTTP 404 Not Found from https://hooks.invalid/…",
        "RemoteProtocolError from http://[::1]:8080",
        "webhook host 'b' could not be resolved; nothing was sent",
        "[Errno 111] Connection refused",
        "webhook url must be an absolute http(s) URL, got '<webhook url>'",
        "http:// is only allowed for loopback hosts, got 'http://h.invalid/…' (set x)",
        "payload_truncated",
    ],
)
def test_reading_leaves_a_clean_error_alone(text: str) -> None:
    assert sanitize_stored_error(text) == text


def test_webhook_audit_entries_record_the_url_without_secrets(
    tmp_path: Path, audit: Path
) -> None:
    db = tmp_path / "registry.db"
    hook_id = _hook(db)
    store.update_webhook(
        hook_id,
        actor="test",
        url=_URL.replace("hooks.invalid", "new.invalid"),
        db_path=db,
        allow_insecure_url=True,
        allow_internal_targets=True,
    )
    text = audit.read_text()
    assert "webhook.create" in text and "webhook.update" in text
    assert "hooks.invalid" in text and "new.invalid" in text
    _assert_no_secrets(text)
    stored = store.get_webhook(hook_id, db_path=db)
    assert _TOKEN in stored["url"]  # the subscription itself is unchanged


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
