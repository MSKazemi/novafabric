"""Commands that hand data to a service end when it is stuck or its URL is malformed.

Bugs, each from a command a person runs:

* ``nova audit-log tail --syslog`` waited without a limit for a local receiver that
  accepted the connection and then read nothing.
* Signing with an ``aws_kms`` profile waited 60 seconds for each attempt to connect,
  so a capture or ``nova redact`` hung for minutes when KMS could not be reached.
* ``nova lineage emit-openlineage`` ended in a traceback for a malformed URL, and for a
  server that does not speak HTTP: ``http.client.HTTPException`` is not an ``OSError``.

No network here: the receivers are sockets of this process, on loopback or a path.
"""

from __future__ import annotations

import http.client
import json
import socket
import time
import traceback
import urllib.error
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.audit import sinks
from novafabric.audit.sinks import SinkError, SyslogSink
from novafabric.cli.main import app
from novafabric.lineage import _ol_transport

runner = CliRunner()
SECRET = "hidden-" + "word"


# --- nova audit-log tail --syslog -------------------------------------------------------


@pytest.fixture
def short_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sinks, "SYSLOG_TIMEOUT_S", 0.2)


@pytest.fixture
def stuck_receiver(monkeypatch: pytest.MonkeyPatch) -> Any:
    """A TCP receiver on loopback that takes connections and never reads.

    The buffers on both sides are small, so one record of ordinary size fills them.
    """

    class _SmallBuffer(socket.socket):
        def connect(self, address: Any) -> None:
            self.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
            super().connect(address)

    monkeypatch.setattr(sinks.socket, "socket", _SmallBuffer)
    with socket.socket() as server:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        yield f"127.0.0.1:{server.getsockname()[1]}"


def test_the_syslog_wait_is_limited_for_every_transport(tmp_path: Path) -> None:
    with socket.socket() as tcp, socket.socket(socket.AF_UNIX) as unix:
        tcp.bind(("127.0.0.1", 0))
        tcp.listen(1)
        path = tmp_path / "log"
        unix.bind(str(path))
        unix.listen(1)
        address = f"127.0.0.1:{tcp.getsockname()[1]}"
        for target, transport in ((address, "tcp"), (address, "udp"), (str(path), "unix")):
            with SyslogSink(target, transport=transport) as sink:
                assert sink._sock.gettimeout() == 30


def test_a_syslog_receiver_that_reads_nothing_is_a_sink_error(
    short_wait: None, stuck_receiver: str
) -> None:
    with SyslogSink(stuck_receiver, transport="tcp") as sink:
        started = time.monotonic()
        with pytest.raises(SinkError, match="timed out"):
            sink.write("x" * 200_000)
        assert time.monotonic() - started < 10
        assert sink.messages_sent == 0


def test_a_syslog_connect_that_gets_no_answer_is_a_sink_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    waits: list[float | None] = []

    class _Dropped(socket.socket):
        def connect(self, address: Any) -> None:
            waits.append(self.gettimeout())
            raise TimeoutError("timed out")

    monkeypatch.setattr(sinks.socket, "socket", _Dropped)
    with pytest.raises(SinkError, match="cannot reach syslog endpoint .*timed out"):
        SyslogSink("127.0.0.1:601", transport="tcp")
    assert waits == [30]


def test_audit_log_tail_ends_when_the_syslog_receiver_is_stuck(
    short_wait: None, stuck_receiver: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "dash.jsonl"
    record = {
        "audit_id": "a1", "ts": "2026-07-12T12:00:00+00:00", "action": "retention.apply",
        "args": {"note": "x y " * 15_000}, "actor_token_fp": "fp", "result": "ok",
    }
    log.write_text(json.dumps(record) + "\n", encoding="utf-8")
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(log))
    result = runner.invoke(
        app,
        ["audit-log", "tail", "--source", "dashboard",
         "--syslog", stuck_receiver, "--syslog-transport", "tcp"],
    )
    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert "not delivered" in " ".join(result.output.split())


# --- an aws_kms signing profile ---------------------------------------------------------


def test_kms_signing_waits_ten_seconds_to_connect_and_keeps_its_attempts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    boto3 = pytest.importorskip("boto3")
    from novafabric.trust.novaseal.signing_backend import AwsKmsSigningBackend

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "x")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "y")
    config = AwsKmsSigningBackend("alias/k", tmp_path / "c.pem")._get_client().meta.config
    plain = boto3.client("kms", region_name="us-east-1").meta.config
    assert config.connect_timeout == 10
    assert config.read_timeout == plain.read_timeout
    assert config.retries == plain.retries


def _kms_backends(folder: Path) -> list[Any]:
    from novafabric.trust.novaseal import signing_backend as backends

    signing = backends.AwsKmsSigningBackend("alias/k", folder / "c.pem")
    wrapping = backends.AwsKmsWrappingBackend("alias/k")
    return [
        lambda: signing.sign_digest(b"0" * 32),
        lambda: wrapping.wrap_key(b"0" * 32),
        lambda: wrapping.unwrap_key(b"0" * 32),
    ]


@pytest.mark.parametrize("variable", ["AWS_ENDPOINT_URL", "AWS_ENDPOINT_URL_KMS"])
@pytest.mark.parametrize(
    "endpoint",
    [
        f"http://nova:{SECRET}@127.0.0.1:1",
        f"http://127.0.0.1:1/?key={SECRET}",
        f"http://127.0.0.1:1/#{SECRET}",
        f"nova:{SECRET}@127.0.0.1",
        f"http://nova:{SECRET}@127.0.0.1:1/a b",
        f"http://nova:{SECRET}",
        f"http://nova%3A{SECRET}%40127.0.0.1:1",
    ],
)
def test_a_kms_error_does_not_quote_a_password_of_the_endpoint_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, endpoint: str, variable: str
) -> None:
    pytest.importorskip("boto3")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "x")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "y")
    monkeypatch.setenv("AWS_MAX_ATTEMPTS", "1")
    monkeypatch.delenv("AWS_ENDPOINT_URL", raising=False)
    monkeypatch.setenv(variable, endpoint)
    for call in _kms_backends(tmp_path):
        with pytest.raises(Exception) as caught:  # noqa: PT011 — any type, no secret
            call()
        shown = "".join(traceback.format_exception(caught.value))
        assert SECRET not in shown
        assert "KMS" in str(caught.value)


def test_a_kms_error_is_unchanged_when_the_endpoint_url_holds_no_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("boto3")
    from botocore.exceptions import EndpointConnectionError

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "x")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "y")
    monkeypatch.setenv("AWS_MAX_ATTEMPTS", "1")
    monkeypatch.setenv("AWS_ENDPOINT_URL", "http://127.0.0.1:1")
    for call in _kms_backends(tmp_path):
        with pytest.raises(EndpointConnectionError, match="http://127.0.0.1:1"):
            call()


# --- nova lineage emit-openlineage ------------------------------------------------------


@pytest.fixture
def capsule(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("OPENLINEAGE_URL", raising=False)
    monkeypatch.delenv("OPENLINEAGE_FILE", raising=False)
    folder = tmp_path / "01FAKEULIDTEST001"
    folder.mkdir()
    manifest = {
        "run_id": folder.name, "command": ["true"], "exit_code": 0, "status": "success",
        "created_at": "2026-05-08T12:00:00.000000Z",
        "finished_at": "2026-05-08T12:01:00.000000Z",
    }
    (folder / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    return folder


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:notaport",
        f"http://nova:{SECRET}@127.0.0.1:5000",
        "http://127.0.0.1:5000/a b",
        "http://[::1",
        "http://",
    ],
)
@pytest.mark.parametrize("named_by", ["option", "environment"])
def test_emit_openlineage_reports_a_malformed_url(
    capsule: Path, url: str, named_by: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    args = ["lineage", "emit-openlineage", str(capsule)]
    if named_by == "option":
        args += ["--output", url]
    else:
        monkeypatch.setenv("OPENLINEAGE_URL", url)
    result = runner.invoke(app, args)
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert "failed" in result.output
    assert SECRET not in result.output


def test_emit_openlineage_reports_a_server_that_does_not_speak_http(
    capsule: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def answer(*_args: Any, **_kwargs: Any) -> Any:
        raise http.client.BadStatusLine("SSH-2.0-server")

    monkeypatch.setattr(_ol_transport, "_open", answer)
    result = runner.invoke(
        app, ["lineage", "emit-openlineage", str(capsule), "--output", "http://127.0.0.1:22"]
    )
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert "delivery to http://127.0.0.1:22" in result.output


@pytest.mark.parametrize(
    "error",
    [
        http.client.BadStatusLine("\x1b[2J\x1b[31mdelivered\r\n✓ all sent \u202e" + "x" * 5000),
        urllib.error.HTTPError("http://h", 500, "\x1b[2Jdelivered\r\n✓ all sent", None, None),  # type: ignore[arg-type]
    ],
)
def test_emit_openlineage_shows_the_text_of_a_server_on_one_line(
    capsule: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    def answer(*_args: Any, **_kwargs: Any) -> Any:
        raise error

    monkeypatch.setattr(_ol_transport, "_open", answer)
    result = runner.invoke(
        app, ["lineage", "emit-openlineage", str(capsule), "--output", "http://127.0.0.1:22"]
    )
    assert result.exit_code == 1, result.output
    line = next(x for x in result.output.split("\n") if "delivery to" in x)
    assert "delivered" in line and "later capsules not sent" in line
    assert line.isprintable()
    assert len(line) < 600
