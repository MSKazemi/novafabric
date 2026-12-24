"""Queued, retried OTLP export with a receipt, against a local stub receiver only."""

from __future__ import annotations

import hashlib
import json
import logging
import stat
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.interop import otlp_delivery
from novafabric.interop.otlp_delivery import ExportQueue, ExportQueueFullError, deliver_capsule
from novafabric.interop.otlp_export import OtlpExportError

PROMPT = "PROMPT-TEXT-MUST-STAY-LOCAL"
SECRET = "sk-lf-" + "FAKE" * 6
RUN_ID = "01HZY0000000000000000000AA"
HOSTS = ("127.0.0.1",)
ACCEPTED = (200, {}, b"{}")


def _capsule(tmp_path: Path, name: str = "capsule") -> Path:
    directory = tmp_path / name
    directory.mkdir()
    (directory / "capsule.yaml").write_text(
        yaml.safe_dump({"run_id": RUN_ID, "status": "success", "agent_name": "planner"}),
        encoding="utf-8",
    )
    call = {
        "gen_ai.request.model": "model-a",
        "gen_ai.request.messages": [{"role": "user", "content": PROMPT}],
    }
    (directory / "model-calls.jsonl").write_text(json.dumps(call) + "\n", encoding="utf-8")
    return directory


def _state(directory: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(directory)): path.read_bytes()
        for path in sorted(directory.rglob("*"))
        if path.is_file()
    }


@dataclass
class Stub:
    """Replies with each scripted entry in turn, then repeats the last one.

    An entry of ``None`` closes the connection without any reply.
    """

    url: str = ""
    script: list[tuple[int, dict[str, str], bytes] | None] = field(
        default_factory=lambda: [ACCEPTED]
    )
    bodies: list[bytes] = field(default_factory=list)
    receipts: Path | None = None
    seen_receipts: list[dict[str, Any]] = field(default_factory=list)


@pytest.fixture
def stub() -> Iterator[Stub]:
    state = Stub()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 -- http.server's name
            length = int(self.headers.get("content-length", "0"))
            state.bodies.append(self.rfile.read(length))
            if state.receipts is not None:
                state.seen_receipts += [
                    json.loads(path.read_bytes()) for path in state.receipts.glob("*.json")
                ]
            entry = state.script[min(len(state.bodies), len(state.script)) - 1]
            if entry is None:
                self.close_connection = True
                return
            status, headers, body = entry
            self.send_response(status)
            for key, value in headers.items():
                self.send_header(key, value)
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    state.url = f"http://127.0.0.1:{server.server_address[1]}/api/public/otel/v1/traces"
    yield state
    server.shutdown()
    server.server_close()


@pytest.fixture(autouse=True)
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The delays between attempts, recorded instead of slept."""
    recorded: list[float] = []
    monkeypatch.setattr(otlp_delivery, "_sleep", recorded.append)
    return recorded


def _deliver(tmp_path: Path, url: str, **kwargs: Any) -> otlp_delivery.DeliveryResult:
    kwargs.setdefault("allowed_hosts", HOSTS)
    kwargs.setdefault("receipt_dir", tmp_path / "receipts")
    capsule = tmp_path / "capsule"
    if not capsule.exists():
        _capsule(tmp_path)
    return deliver_capsule(capsule, url, **kwargs)


def _receipt(result: otlp_delivery.DeliveryResult) -> dict[str, Any]:
    assert result.receipt_path is not None
    return json.loads(result.receipt_path.read_bytes())


# -- receipt ----------------------------------------------------------------


def test_an_accepted_delivery_leaves_a_receipt_outside_the_capsule(
    tmp_path: Path, stub: Stub
) -> None:
    capsule = _capsule(tmp_path)
    before = _state(capsule)

    result = _deliver(tmp_path, stub.url, headers={"Authorization": f"Bearer {SECRET}"})

    assert (result.status, result.attempts, result.possibly_delivered) == ("accepted", 1, True)
    assert _state(capsule) == before
    assert result.receipt_path is not None
    assert result.receipt_path.parent == tmp_path / "receipts"
    assert stat.S_IMODE(result.receipt_path.stat().st_mode) == 0o600
    receipt = _receipt(result)
    assert receipt["receipt_version"] == 1
    assert receipt["run_id"] == RUN_ID
    assert receipt["seal_status"] == "absent"
    assert receipt["outcome"] == "accepted"
    assert receipt["spans_sent"] == 2
    assert receipt["rejected_spans"] == 0
    assert receipt["request_sha256"] == hashlib.sha256(stub.bodies[0]).hexdigest()
    assert receipt["destination"] == stub.url.removesuffix("/api/public/otel/v1/traces")
    ((attempt),) = receipt["attempts"]
    assert (attempt["status"], attempt["http_status"]) == ("accepted", 200)
    assert receipt["started_at"] <= attempt["at"] <= receipt["finished_at"]


def test_the_receipt_holds_no_header_value_path_or_content(tmp_path: Path, stub: Stub) -> None:
    result = _deliver(
        tmp_path, stub.url, headers={"Authorization": f"Bearer {SECRET}", "x-project": "p-77"}
    )

    assert result.receipt_path is not None
    text = result.receipt_path.read_text(encoding="utf-8")
    for absent in (SECRET, "p-77", "Authorization", "/api/public", PROMPT):
        assert absent not in text


def test_a_receipt_exists_before_the_request_is_sent(tmp_path: Path, stub: Stub) -> None:
    """A process that dies mid-send leaves a record that the outcome is unknown."""
    stub.receipts = tmp_path / "receipts"

    _deliver(tmp_path, stub.url)

    (seen,) = stub.seen_receipts
    assert (seen["outcome"], seen["finished_at"]) == ("sending", None)


@pytest.mark.parametrize("where", ["receipts", "."])
def test_a_receipt_directory_inside_a_capsule_is_refused(
    tmp_path: Path, stub: Stub, where: str
) -> None:
    capsule = _capsule(tmp_path)
    before = _state(capsule)

    with pytest.raises(OtlpExportError, match="inside a capsule"):
        _deliver(tmp_path, stub.url, receipt_dir=capsule / where)

    assert _state(capsule) == before
    assert stub.bodies == []


def test_a_link_into_a_capsule_is_not_a_way_in(tmp_path: Path, stub: Stub) -> None:
    capsule = _capsule(tmp_path)
    (tmp_path / "alias").symlink_to(capsule)

    with pytest.raises(OtlpExportError, match="inside a capsule"):
        _deliver(tmp_path, stub.url, receipt_dir=tmp_path / "alias")

    assert stub.bodies == []


def test_nothing_is_sent_when_the_receipt_cannot_be_written(tmp_path: Path, stub: Stub) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("a file, not a directory", encoding="utf-8")

    with pytest.raises(OtlpExportError, match="receipt.*nothing was sent"):
        _deliver(tmp_path, stub.url, receipt_dir=blocker)

    assert stub.bodies == []


def test_a_receipt_lost_after_sending_says_the_request_left(
    tmp_path: Path, stub: Stub, monkeypatch: pytest.MonkeyPatch
) -> None:
    write = otlp_delivery.atomic_write_bytes
    calls: list[Path] = []

    def disk_fills_up(path: Path, data: bytes, *, mode: int | None) -> Path:
        calls.append(path)
        if len(calls) > 1:
            raise OSError("no space left")
        return write(path, data, mode=mode)

    monkeypatch.setattr(otlp_delivery, "atomic_write_bytes", disk_fills_up)

    with pytest.raises(OtlpExportError, match="receipt.*the request was sent"):
        _deliver(tmp_path, stub.url)

    assert len(stub.bodies) == 1


# -- retry ------------------------------------------------------------------


@pytest.mark.parametrize("status", [429, 502, 503, 504])
def test_a_retryable_status_is_sent_again_with_the_same_bytes(
    tmp_path: Path, stub: Stub, waits: list[float], status: int
) -> None:
    stub.script = [(status, {}, b""), ACCEPTED]

    result = _deliver(tmp_path, stub.url)

    assert (result.status, result.attempts) == ("accepted", 2)
    first, second = stub.bodies
    assert first == second
    assert len(waits) == 1
    assert [a["http_status"] for a in _receipt(result)["attempts"]] == [status, 200]


@pytest.mark.parametrize("max_attempts", [1, 3, 5])
def test_retries_stop_at_max_attempts(
    tmp_path: Path, stub: Stub, waits: list[float], max_attempts: int
) -> None:
    stub.script = [(503, {}, b"")]

    result = _deliver(tmp_path, stub.url, max_attempts=max_attempts)

    assert (result.status, result.attempts) == ("retryable", max_attempts)
    assert len(stub.bodies) == max_attempts
    assert len(waits) == max_attempts - 1
    assert _receipt(result)["outcome"] == "retryable"


@pytest.mark.parametrize(("asked", "least", "most"), [("7", 7.0, 7.0), ("86400", 30.0, 30.0)])
def test_retry_after_is_honoured_up_to_thirty_seconds(
    tmp_path: Path, stub: Stub, waits: list[float], asked: str, least: float, most: float
) -> None:
    stub.script = [(429, {"retry-after": asked}, b""), ACCEPTED]

    _deliver(tmp_path, stub.url)

    (wait,) = waits
    assert least <= wait <= most


@pytest.mark.parametrize(
    ("reply", "outcome"),
    [
        ((401, {}, b""), "rejected"),
        ((408, {}, b""), "rejected"),
        ((500, {}, b""), "rejected"),
        ((307, {"location": "http://127.0.0.1:1/x"}, b""), "rejected"),
        ((200, {}, b'{"partialSuccess":{"rejectedSpans":"1"}}'), "partial"),
        ((200, {}, b"<html>sign in</html>"), "unconfirmed"),
    ],
)
def test_other_answers_are_not_retried(
    tmp_path: Path,
    stub: Stub,
    waits: list[float],
    reply: tuple[int, dict[str, str], bytes],
    outcome: str,
) -> None:
    stub.script = [reply]

    result = _deliver(tmp_path, stub.url)

    assert (result.status, result.attempts) == (outcome, 1)
    assert len(stub.bodies) == 1
    assert waits == []


def test_no_reply_is_retried_and_stays_marked_as_possibly_delivered(
    tmp_path: Path, stub: Stub
) -> None:
    stub.script = [None, ACCEPTED]

    result = _deliver(tmp_path, stub.url)

    assert (result.status, result.attempts) == ("accepted", 2)
    receipt = _receipt(result)
    assert [a["status"] for a in receipt["attempts"]] == ["unconfirmed", "accepted"]
    assert receipt["possibly_duplicated"] is True


def test_no_reply_then_refusal_is_still_possibly_delivered(tmp_path: Path, stub: Stub) -> None:
    stub.script = [None, (401, {}, b"")]

    result = _deliver(tmp_path, stub.url)

    assert (result.status, result.possibly_delivered) == ("rejected", True)
    assert _receipt(result)["possibly_delivered"] is True
    assert _receipt(result)["possibly_duplicated"] is False


@pytest.mark.parametrize(
    ("status", "possibly"),
    # A refusal did not take the request; a failing server or gateway may have.
    [(401, False), (429, False), (503, False), (500, True), (502, True), (504, True)],
)
def test_possibly_delivered_follows_what_the_status_says(
    tmp_path: Path, stub: Stub, status: int, possibly: bool
) -> None:
    stub.script = [(status, {}, b"")]

    result = _deliver(tmp_path, stub.url, max_attempts=2)

    assert result.possibly_delivered is possibly
    assert _receipt(result)["possibly_delivered"] is possibly
    assert _receipt(result)["possibly_duplicated"] is (possibly and result.attempts > 1)


def test_an_unreachable_endpoint_is_retried_and_nothing_was_delivered(
    tmp_path: Path, waits: list[float]
) -> None:
    result = _deliver(tmp_path, "http://127.0.0.1:1/v1/traces", timeout_s=2)

    assert (result.status, result.attempts) == ("unreachable", 3)
    assert result.possibly_delivered is False
    assert len(waits) == 2
    assert _receipt(result)["possibly_delivered"] is False


# -- opt-in limits ----------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "hosts", "message"),
    [
        ("https://collector.example.com/v1/traces", ("other.example.com",), "allowed_hosts"),
        ("https://collector.example.com/v1/traces", (), "allowed_hosts"),
        ("https://collector.example.com/v1/traces", "collector.example.com", "allowed_hosts"),
        ("http://collector.example.com/v1/traces", ("collector.example.com",), "https"),
    ],
)
def test_a_destination_must_be_allowlisted_and_use_tls(
    tmp_path: Path, url: str, hosts: Any, message: str
) -> None:
    with pytest.raises(OtlpExportError, match=message):
        ExportQueue(url, allowed_hosts=hosts, receipt_dir=tmp_path / "receipts")
    with pytest.raises(OtlpExportError, match=message):
        _deliver(tmp_path, url, allowed_hosts=hosts)

    assert not (tmp_path / "receipts").exists()


@pytest.mark.parametrize(
    "limits",
    [
        {"max_pending": 0},  # queue.Queue reads 0 as unbounded
        {"max_pending": -1},
        {"max_pending": 1001},
        {"max_attempts": 0},
        {"max_attempts": 6},
        {"timeout_s": 0},
        {"timeout_s": float("inf")},
        {"timeout_s": float("nan")},
    ],
)
def test_a_limit_that_would_unbound_the_export_is_refused(
    tmp_path: Path, limits: dict[str, Any]
) -> None:
    with pytest.raises(OtlpExportError, match=next(iter(limits))):
        ExportQueue(
            "https://c.example.com/v1/traces",
            allowed_hosts=("c.example.com",),
            receipt_dir=tmp_path / "receipts",
            **limits,
        )


# -- queue ------------------------------------------------------------------


def _queue(tmp_path: Path, url: str, **kwargs: Any) -> ExportQueue:
    return ExportQueue(url, allowed_hosts=HOSTS, receipt_dir=tmp_path / "receipts", **kwargs)


def test_a_full_queue_refuses_at_once(tmp_path: Path, stub: Stub) -> None:
    pending = _queue(tmp_path, stub.url, max_pending=2)
    pending.submit(tmp_path / "a")
    pending.submit(tmp_path / "b")

    with pytest.raises(ExportQueueFullError, match="2"):
        pending.submit(tmp_path / "c")

    assert len(pending) == 2
    assert stub.bodies == []  # submitting sends nothing


def test_drain_delivers_in_order_and_one_bad_capsule_does_not_stop_the_rest(
    tmp_path: Path, stub: Stub
) -> None:
    pending = _queue(tmp_path, stub.url)
    good, broken, last = (_capsule(tmp_path, name) for name in ("good", "broken", "last"))
    (broken / ".seal").write_text("not a seal", encoding="utf-8")
    for capsule in (good, broken, last):
        pending.submit(capsule)

    results = pending.drain()

    assert [(r.capsule_dir, r.status, r.attempts) for r in results] == [
        (good, "accepted", 1),
        (broken, "refused", 0),
        (last, "accepted", 1),
    ]
    assert "seal" in (results[1].error or "")
    assert results[1].receipt_path is None
    assert len(stub.bodies) == 2
    assert len(list((tmp_path / "receipts").glob("*.json"))) == 2
    assert len(pending) == 0
    assert pending.drain() == []


def test_drain_does_not_call_a_sent_capsule_refused_when_its_receipt_is_lost(
    tmp_path: Path, stub: Stub, monkeypatch: pytest.MonkeyPatch
) -> None:
    write = otlp_delivery.atomic_write_bytes
    calls: list[Path] = []

    def disk_fills_up(path: Path, data: bytes, *, mode: int | None) -> Path:
        calls.append(path)
        if len(calls) > 1:
            raise OSError("no space left")
        return write(path, data, mode=mode)

    monkeypatch.setattr(otlp_delivery, "atomic_write_bytes", disk_fills_up)
    pending = _queue(tmp_path, stub.url)
    pending.submit(_capsule(tmp_path, "one"))
    pending.submit(_capsule(tmp_path, "two"))

    first, second = pending.drain()

    assert (first.status, first.attempts, first.possibly_delivered) == ("accepted", 1, True)
    assert "the request was sent" in (first.error or "")
    # The second could not get its first receipt, so it never left.
    assert (second.status, second.attempts, second.possibly_delivered) == ("refused", 0, False)
    assert len(stub.bodies) == 1


def test_a_queue_keeps_its_own_copy_of_the_headers(tmp_path: Path, stub: Stub) -> None:
    headers = {"Authorization": f"Bearer {SECRET}"}
    pending = _queue(tmp_path, stub.url, headers=headers)
    headers["Authorization"] = "bad\r\nvalue"
    pending.submit(_capsule(tmp_path))

    (result,) = pending.drain()

    assert result.status == "accepted"
    assert SECRET not in repr(pending)


def test_a_time_before_1970_is_left_out_of_the_span(tmp_path: Path, stub: Stub) -> None:
    pending = _queue(tmp_path, stub.url)
    capsule = _capsule(tmp_path)
    (capsule / "model-calls.jsonl").write_text(
        '{"gen_ai.request.model": "model-a", "started_at": "0001-01-01T00:00:00"}\n',
        encoding="utf-8",
    )
    pending.submit(capsule)

    (result,) = pending.drain()

    assert result.status == "accepted"
    # OTLP times are unsigned: an earlier one is not sent rather than sent negative.
    assert b'"startTimeUnixNano":"-' not in stub.bodies[0].replace(b" ", b"")


def test_drain_reports_a_record_it_cannot_encode_and_goes_on(
    tmp_path: Path, stub: Stub
) -> None:
    record = '{"gen_ai.request.model": ' + "[" * 100_000 + "]" * 100_000 + "}"
    pending = _queue(tmp_path, stub.url)
    bad, good = (_capsule(tmp_path, name) for name in ("bad", "good"))
    (bad / "model-calls.jsonl").write_text(record + "\n", encoding="utf-8")
    pending.submit(bad)
    pending.submit(good)

    first, second = pending.drain()

    assert (first.status, first.attempts) == ("refused", 0)
    assert "cannot be encoded" in (first.error or "")
    assert second.status == "accepted"
    assert len(stub.bodies) == 1


# -- tenants and credentials ------------------------------------------------


def test_each_queue_sends_only_its_own_capsules_with_its_own_credentials(
    tmp_path: Path, stub: Stub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two projects, interleaved. Neither environment nor capsule picks the credentials."""
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "ambient-key")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_HEADERS", "Authorization=ambient-key")
    sent: list[tuple[str, str]] = []
    post = otlp_delivery._post

    def recording(url: str, headers: Any, body: bytes, timeout_s: float) -> Any:
        run = "alpha" if b"run-alpha" in body else "beta"
        sent.append((run, headers["Authorization"]))
        return post(url, headers, body, timeout_s)

    monkeypatch.setattr(otlp_delivery, "_post", recording)
    queues = {}
    for project in ("alpha", "beta"):
        capsule = _capsule(tmp_path, project)
        (capsule / "capsule.yaml").write_text(
            yaml.safe_dump(
                {
                    "run_id": f"run-{project}",
                    "status": "success",
                    # A capsule cannot redirect its own export.
                    "otlp_endpoint": "https://elsewhere.example.com/v1/traces",
                    "headers": {"Authorization": "from-the-capsule"},
                }
            ),
            encoding="utf-8",
        )
        queues[project] = _queue(
            tmp_path, stub.url, headers={"Authorization": f"Bearer key-{project}"}
        )
        queues[project].submit(capsule)

    for project in ("beta", "alpha"):
        assert [r.status for r in queues[project].drain()] == ["accepted"]

    assert sent == [("beta", "Bearer key-beta"), ("alpha", "Bearer key-alpha")]


@pytest.mark.parametrize(
    "reply", [ACCEPTED, (401, {}, b""), (503, {}, b""), None, (200, {}, b"<html>")]
)
def test_the_credential_reaches_no_log_result_or_receipt(
    tmp_path: Path,
    stub: Stub,
    caplog: pytest.LogCaptureFixture,
    reply: tuple[int, dict[str, str], bytes] | None,
) -> None:
    stub.script = [reply]
    caplog.set_level(logging.DEBUG)  # the HTTP library's traces included

    result = _deliver(tmp_path, stub.url, headers={"Authorization": f"Bearer {SECRET}"})

    assert caplog.records  # otherwise the next line proves nothing
    assert SECRET not in caplog.text
    assert SECRET not in "".join(repr(record.args) for record in caplog.records)
    assert SECRET not in repr(result)
    assert result.receipt_path is not None
    assert SECRET not in result.receipt_path.read_text(encoding="utf-8")
