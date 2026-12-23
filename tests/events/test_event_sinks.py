"""Sink behavior: local log, webhook delivery, bounded retry, fail-safe (ADR-0137 D3/D4)."""

from __future__ import annotations

import json
import socket
from pathlib import Path
from typing import Any

import pytest

from novafabric.events.signing import SIGNATURE_HEADER, sign_record
from novafabric.events.sinks import FileSink, MultiSink, NullSink, WebhookSink

RECORD: dict[str, Any] = {
    "schema_version": "0.1.0",
    "event_id": "01J8ZQK7M7QM4YZ2K7N9DPBYK2",
    "type": "capsule.created",
    "subject": {"kind": "capsule", "ref": "run-abc", "digest": None},
    "occurred_at": "2026-07-15T00:00:00.000000Z",
    "payload": {"status": "success"},
}


def _free_closed_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class TestNullAndFileSinks:
    def test_null_sink_is_noop(self) -> None:
        NullSink().send(RECORD)  # must not raise, must not write anything

    def test_file_sink_appends_json_lines(self, tmp_path: Path) -> None:
        sink = FileSink(tmp_path / "sub" / "events.jsonl")
        sink.send(RECORD)
        sink.send(RECORD)
        lines = (tmp_path / "sub" / "events.jsonl").read_text().splitlines()
        assert len(lines) == 2
        assert json.loads(lines[0]) == RECORD

    def test_file_sink_starts_a_new_line_after_a_record_cut_short(
        self, tmp_path: Path
    ) -> None:
        # A writer killed mid-record leaves bytes with no newline. The next
        # event must not be glued onto them: readers skip the merged line,
        # which lost the new event as well as the cut one.
        log = tmp_path / "events.jsonl"
        whole = json.dumps(RECORD) + "\n"
        log.write_text(whole + '{"schema_version": "0.1.0", "event_id": "01J8', encoding="utf-8")

        FileSink(log).send(RECORD)

        lines = log.read_text(encoding="utf-8").split("\n")
        assert lines[0] == whole.rstrip("\n")
        assert lines[1] == '{"schema_version": "0.1.0", "event_id": "01J8'
        assert json.loads(lines[2]) == RECORD
        assert lines[3] == ""  # the new record is newline-terminated
        assert len(lines) == 4

    def test_file_sink_adds_no_blank_line_after_a_whole_record(self, tmp_path: Path) -> None:
        log = tmp_path / "events.jsonl"
        log.write_text(json.dumps(RECORD) + "\n", encoding="utf-8")

        FileSink(log).send(RECORD)

        raw = log.read_text(encoding="utf-8")
        assert "\n\n" not in raw
        assert [json.loads(line) for line in raw.splitlines()] == [RECORD, RECORD]

    def test_file_sink_keeps_non_ascii_text_as_utf8(self, tmp_path: Path) -> None:
        log = tmp_path / "events.jsonl"
        record = {**RECORD, "payload": {"label": "café ✓"}}

        FileSink(log).send(record)

        raw = log.read_bytes()
        assert "café ✓".encode() in raw  # ensure_ascii=False, written as UTF-8
        assert json.loads(raw.decode("utf-8")) == record

    def test_file_sink_failure_still_raises_to_the_emitter(self, tmp_path: Path) -> None:
        # The emitter (and MultiSink) swallow a sink failure; FileSink itself
        # must still report it rather than claim the record was written.
        blocker = tmp_path / "not-a-dir"
        blocker.write_text("x", encoding="utf-8")
        with pytest.raises(OSError):
            FileSink(blocker / "events.jsonl").send(RECORD)


class TestWebhookSink:
    def test_webhook_fires(self, webhook_server: Any) -> None:
        WebhookSink(webhook_server.url, backoff_s=0.0).send(RECORD)
        assert len(webhook_server.received) == 1
        request = webhook_server.received[0]
        assert json.loads(request["body"]) == RECORD
        assert request["headers"]["Content-Type"] == "application/json"
        assert SIGNATURE_HEADER not in request["headers"]

    def test_signature_header_sent_for_signed_record(self, webhook_server: Any) -> None:
        signed = sign_record(RECORD, b"s3cret", "ci")
        WebhookSink(webhook_server.url, backoff_s=0.0).send(signed)
        request = webhook_server.received[0]
        assert request["headers"][SIGNATURE_HEADER] == signed["signature"]["value"]

    def test_retries_are_bounded_and_never_raise(self, webhook_server: Any) -> None:
        webhook_server.server.response_code = 500
        sink = WebhookSink(webhook_server.url, max_retries=2, backoff_s=0.0)
        sink.send(RECORD)  # must not raise
        # exactly max_retries + 1 attempts, then give up — no unbounded queue
        assert len(webhook_server.received) == 3

    def test_zero_retries_means_single_attempt(self, webhook_server: Any) -> None:
        webhook_server.server.response_code = 503
        WebhookSink(webhook_server.url, max_retries=0, backoff_s=0.0).send(RECORD)
        assert len(webhook_server.received) == 1

    def test_unreachable_endpoint_never_raises(self) -> None:
        url = f"http://127.0.0.1:{_free_closed_port()}/hook"
        WebhookSink(url, max_retries=1, backoff_s=0.0, timeout_s=0.5).send(RECORD)


class TestMultiSink:
    def test_fans_out_and_isolates_failures(self, tmp_path: Path) -> None:
        class BoomSink:
            def send(self, record: dict[str, Any]) -> None:
                raise RuntimeError("boom")

        log = tmp_path / "events.jsonl"
        multi = MultiSink([BoomSink(), FileSink(log)])
        multi.send(RECORD)  # must not raise; file sink still delivered
        assert len(log.read_text().splitlines()) == 1


# --- review misc-2-04: a webhook URL is a credential --------------------------

_SECRET = "XXXXSECRETTOKENXXXX"
_SLACK = f"https://hooks.slack.com/services/T000/B000/{_SECRET}"


def test_failed_delivery_never_logs_or_returns_the_webhook_url(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import logging

    import httpx

    from novafabric.events.sinks import WebhookSink

    def fail(_client: object, request: httpx.Request, **_kw: object) -> httpx.Response:
        url = request.url
        response = httpx.Response(404, request=request)
        raise httpx.HTTPStatusError(
            f"Client error '404 Not Found' for url '{url}'", request=request, response=response
        )

    monkeypatch.setattr(httpx.Client, "send", fail)
    with caplog.at_level(logging.WARNING, logger="novafabric.events.sinks"):
        result = WebhookSink(_SLACK, max_retries=0, backoff_s=0).deliver({"k": "v"})
    assert result.ok is False
    assert result.error is not None and _SECRET not in result.error
    assert "hooks.slack.com" in result.error  # still says where it failed
    assert _SECRET not in caplog.text and "hooks.slack.com" in caplog.text


def test_redact_url_keeps_scheme_and_host_only() -> None:
    from novafabric.events.hygiene import redact_url

    assert redact_url(_SLACK) == "https://hooks.slack.com/…"
    assert redact_url("https://user:pw@example.com:8443/") == "https://example.com:8443"
    assert redact_url("https://example.com/hook?token=abc") == "https://example.com/…"
    assert redact_url("not a url") == "<webhook url>"


@pytest.mark.parametrize(
    "url",
    [
        # httpx percent-encodes these paths, so the configured spelling never
        # appears verbatim in its error message.
        f"https://hooks.example.com/hook/{_SECRET}/café x",
        f"https://HOOKS.example.com/hook?token={_SECRET} x",
        # userinfo is kept by httpx in the error's URL
        f"https://bot:{_SECRET}@hooks.example.com/hook",
        # httpx leaves a ' unencoded, so the URL in the message holds a quote
        f"https://hooks.example.com/p'q/{_SECRET}",
        f"https://hooks.example.com/x?a='&t={_SECRET}",
        # a quote and a re-encoded character in one URL: only pass 2 sees it
        f"https://hooks.example.com/p'q/caf\u00e9/{_SECRET}",
        f"http://[::1]:8080/hook/{_SECRET}?k=v",
    ],
    ids=[
        "re-encoded-path",
        "re-encoded-query",
        "userinfo",
        "quote-in-path",
        "quote-in-query",
        "quote-and-re-encoded",
        "ipv6",
    ],
)
def test_scrub_url_removes_every_spelling_of_the_url_from_an_httpx_error(url: str) -> None:
    import httpx

    from novafabric.events.hygiene import redact_url, scrub_url

    request = httpx.Request("POST", url)
    response = httpx.Response(404, request=request)
    with pytest.raises(httpx.HTTPStatusError) as info:
        response.raise_for_status()
    scrubbed = scrub_url(str(info.value), url)
    assert _SECRET not in scrubbed
    assert f"for url '{redact_url(url)}'" in scrubbed  # replaced whole, quotes kept
    # A URL on another host in the same text is left alone.
    other = scrub_url("see https://docs.example.org/errors/404", url)
    assert other == "see https://docs.example.org/errors/404"


def test_scrub_url_replaces_a_url_whose_query_holds_a_quote_in_any_message() -> None:
    from novafabric.events.hygiene import scrub_url

    url = f"https://h.example/x?a='&t={_SECRET}"
    for text in (f"Error for url '{url}'", f"failed: {url.upper()}", f"<{url}>"):
        assert _SECRET.lower() not in scrub_url(text, url).lower(), text


@pytest.mark.parametrize(
    ("url", "shown"),
    [
        ("http://[::1]:8080/x", "http://[::1]:8080/…"),
        ("http://[2001:DB8::1]/hook", "http://[2001:db8::1]/…"),
        ("https://[fe80::1]", "https://[fe80::1]"),
    ],
)
def test_redact_url_keeps_ipv6_brackets(url: str, shown: str) -> None:
    from novafabric.events.hygiene import redact_url

    assert redact_url(url) == shown
