"""A password in a configured URL never reaches a log, an error or a record."""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from novafabric.judge import LLMJudge, LLMJudgeAPIError
from novafabric.lineage.federation import coordinator
from novafabric.promote.rekor_client import maybe_publish
from novafabric.trust._rfc3161 import TimestampError, add_rfc3161_timestamp_with_fallback

_SECRET = "s3cr" + "et-pw"


class _Refuse(BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802
        self.rfile.read(int(self.headers.get("content-length", 0)))
        body = self.path.encode()  # a server that quotes the request back
        self.send_response(401)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture(name="url")
def _url(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    monkeypatch.setenv("NO_PROXY", "*")
    server = HTTPServer(("127.0.0.1", 0), _Refuse)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://user:{_SECRET}@127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


def test_tsa_failure_names_the_host_not_the_password(
    url: str, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING), pytest.raises(TimestampError) as raised:
        add_rfc3161_timestamp_with_fallback(b"x", [url])

    assert "127.0.0.1" in str(raised.value)
    assert _SECRET not in str(raised.value) + caplog.text


def test_judge_failure_names_the_host_not_the_password(
    url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "k" + "1")
    judge = LLMJudge("criteria", api_base=url, k_samples=1)

    with pytest.raises(LLMJudgeAPIError) as raised:
        judge.judge("actual")

    assert "401" in str(raised.value)
    assert "127.0.0.1" in str(raised.value)
    assert _SECRET not in str(raised.value)
    assert raised.value.__cause__ is None


def test_federation_site_failure_names_the_host_not_the_password(
    url: str, caplog: pytest.LogCaptureFixture
) -> None:
    request = coordinator.FederationRequest(query_type="blast_radius", root_run_id="r")

    with caplog.at_level(logging.WARNING):
        rows, partial = asyncio.run(coordinator._fan_out(request, [url]))

    assert (rows, partial) == ([], True)
    assert "127.0.0.1" in caplog.text
    assert _SECRET not in caplog.text


def test_refused_federation_site_is_quoted_without_the_password() -> None:
    with pytest.raises(ValueError, match="absolute http") as raised:
        coordinator.create_coordinator_app("c", sites=[f"ftp://user:{_SECRET}@host"])

    assert _SECRET not in str(raised.value)


def test_rekor_failure_names_the_host_not_the_password(
    url: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("NOVA_REKOR_URL", url)

    with caplog.at_level(logging.DEBUG):
        assert maybe_publish(b'{"payload": "", "signatures": []}') is None

    assert "401" in caplog.text
    assert _SECRET not in caplog.text


def test_rekor_rejection_does_not_quote_a_reply_that_echoes_a_query_key(
    url: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    host = url.rsplit("@", 1)[1]
    monkeypatch.setenv("NOVA_REKOR_URL", f"http://{host}?key={_SECRET}")

    with caplog.at_level(logging.DEBUG):
        assert maybe_publish(b'{"payload": "", "signatures": []}') is None

    assert "401" in caplog.text
    assert _SECRET not in caplog.text
