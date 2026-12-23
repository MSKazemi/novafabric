"""Per-call time limit of the read-only evidence server (issues #244, #245).

A tool call that runs past ``--call-timeout`` must come back as a ``timeout``
tool error, never as a late or partial result. The session stays usable, and
while the late call is still running no second tool call starts beside it.

"Slow input" is simulated at the verifier boundary with an event the test
controls, so no test depends on how fast the machine is: the blocked call is
released in ``finally`` and never outlives its test.
"""

from __future__ import annotations

import io
import json
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from novafabric.mcp import evidence_server
from novafabric.mcp.evidence_server import (
    CALL_TIMEOUT,
    DEFAULT_CALL_TIMEOUT_SECONDS,
    MAX_CALL_TIMEOUT_SECONDS,
    SERVER_BUSY,
    EvidenceServer,
    serve,
)
from novafabric.mcp.evidence_tools import EvidenceScope

from .conftest import write_capsule

#: The limit used by these tests. Blocked calls are held by an event, so the
#: limit only has to be long enough that a call meant to succeed (a cold import,
#: a page of a listing) never hits it on a loaded runner.
LIMIT = 2.0
#: How long a test waits for something that should happen at once.
PROMPTLY = 10.0


def _rpc(method: str, params: dict[str, Any] | None = None, req_id: object = 1) -> dict[str, Any]:
    message: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        message["params"] = params
    return message


def _tool(name: str, arguments: dict[str, Any], req_id: object = 1) -> dict[str, Any]:
    return _rpc("tools/call", {"name": name, "arguments": arguments}, req_id)


def _server(runs: Path, call_timeout: float = LIMIT) -> EvidenceServer:
    server = EvidenceServer(EvidenceScope.from_paths([runs]), call_timeout=call_timeout)
    assert server.handle_message(_rpc("initialize", {"protocolVersion": "2025-11-25"}))
    return server


def _result(response: dict[str, Any] | None) -> dict[str, Any]:
    assert response is not None and "result" in response, response
    result: dict[str, Any] = response["result"]
    return result


class _Gate:
    """A stand-in tool that blocks until released, then claims success."""

    def __init__(self, failure: BaseException | None = None) -> None:
        self.calls = 0
        self.started = threading.Event()
        self.release = threading.Event()
        self.finished = threading.Event()
        self.failure = failure

    def verify(self, *_: object, **__: object) -> dict[str, Any]:
        self.calls += 1
        self.started.set()
        self.release.wait(PROMPTLY * 6)
        self.finished.set()
        if self.failure is not None:
            raise self.failure
        return {"capsule": "r1", "sealed": True, "valid": True}


@pytest.fixture
def gate(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Gate]:
    blocked = _Gate()
    monkeypatch.setattr(EvidenceScope, "verify_capsule", blocked.verify)
    try:
        yield blocked
    finally:
        blocked.release.set()
        assert blocked.finished.wait(PROMPTLY) or blocked.calls == 0


def _wait_until_not_busy(server: EvidenceServer) -> dict[str, Any]:
    deadline = time.monotonic() + PROMPTLY
    while True:
        result = _result(server.handle_message(_tool("list_capsules", {})))
        busy = result.get("structuredContent", {}).get("error", {}).get("code") == SERVER_BUSY
        if not busy or time.monotonic() > deadline:
            return result
        time.sleep(0.01)


# -- the limit ---------------------------------------------------------------


def test_a_call_over_the_limit_is_a_timeout_error_not_a_late_result(
    runs: Path, gate: _Gate
) -> None:
    write_capsule(runs, "r1")
    server = _server(runs)
    started = time.monotonic()
    result = _result(server.handle_message(_tool("verify_capsule", {"capsule": "r1"})))
    elapsed = time.monotonic() - started

    assert gate.started.is_set()
    assert result["isError"] is True
    error = result["structuredContent"]["error"]
    assert error["code"] == CALL_TIMEOUT
    assert "verify_capsule" in error["message"] and "--call-timeout" in error["message"]
    assert "valid" not in result["structuredContent"]
    assert '"valid"' not in result["content"][0]["text"]
    assert LIMIT <= elapsed < LIMIT + PROMPTLY


def test_the_late_result_is_discarded_once_the_call_finishes(runs: Path, gate: _Gate) -> None:
    write_capsule(runs, "r1")
    server = _server(runs)
    _result(server.handle_message(_tool("verify_capsule", {"capsule": "r1"}, req_id=1)))
    gate.release.set()
    assert gate.finished.wait(PROMPTLY)

    after = _wait_until_not_busy(server)
    assert after["isError"] is False
    assert [c["capsule"] for c in after["structuredContent"]["capsules"]] == ["r1"]
    assert "valid" not in json.dumps(after)


def test_the_session_still_answers_while_a_late_call_runs(runs: Path, gate: _Gate) -> None:
    write_capsule(runs, "r1")
    server = _server(runs)
    _result(server.handle_message(_tool("verify_capsule", {"capsule": "r1"})))
    assert not gate.finished.is_set()

    assert server.handle_message(_rpc("ping", req_id=2)) == {
        "jsonrpc": "2.0",
        "id": 2,
        "result": {},
    }
    tools = _result(server.handle_message(_rpc("tools/list", req_id=3)))["tools"]
    assert {tool["name"] for tool in tools} == {
        "list_capsules",
        "get_capsule_summary",
        "diff_capsules",
        "get_capsule_lineage",
        "verify_capsule",
        "verify_bundle",
        "replay_support",
    }


def test_no_tool_call_starts_while_a_late_call_still_runs(runs: Path, gate: _Gate) -> None:
    write_capsule(runs, "r1")
    server = _server(runs)
    _result(server.handle_message(_tool("verify_capsule", {"capsule": "r1"})))
    assert gate.calls == 1

    for name, arguments in (
        ("list_capsules", {}),
        ("get_capsule_summary", {"capsule": "r1"}),
        ("verify_capsule", {"capsule": "r1"}),
    ):
        result = _result(server.handle_message(_tool(name, arguments)))
        assert result["isError"] is True
        assert result["structuredContent"]["error"]["code"] == SERVER_BUSY
    assert gate.calls == 1, "a second call ran beside the late one"

    gate.release.set()
    assert gate.finished.wait(PROMPTLY)
    assert _wait_until_not_busy(server)["isError"] is False


def test_the_late_worker_is_a_daemon_thread_python_does_not_wait_for(
    runs: Path, gate: _Gate
) -> None:
    write_capsule(runs, "r1")
    server = _server(runs)
    _result(server.handle_message(_tool("verify_capsule", {"capsule": "r1"})))
    workers = [t for t in threading.enumerate() if t.name == evidence_server.WORKER_THREAD_NAME]
    assert workers, "the late call's worker thread was not found"
    assert all(worker.daemon for worker in workers)


def test_a_timeout_is_logged_without_capsule_data(
    runs: Path, gate: _Gate, caplog: pytest.LogCaptureFixture
) -> None:
    write_capsule(runs, "r1-PRIVATE-NAME")
    server = _server(runs)
    with caplog.at_level("WARNING", logger=evidence_server.__name__):
        server.handle_message(_tool("verify_capsule", {"capsule": "r1-PRIVATE-NAME"}))
    text = caplog.text
    assert "mcp_evidence_tool_timeout" in text and "verify_capsule" in text
    assert "PRIVATE-NAME" not in text


def test_a_late_failure_is_logged_once_by_type_without_its_message(
    monkeypatch: pytest.MonkeyPatch, runs: Path, caplog: pytest.LogCaptureFixture
) -> None:
    write_capsule(runs, "r1")
    late = _Gate(failure=OSError("/very/secret/path PRIVATE"))
    monkeypatch.setattr(EvidenceScope, "verify_capsule", late.verify)
    server = _server(runs)
    with caplog.at_level("WARNING", logger=evidence_server.__name__):
        try:
            result = _result(server.handle_message(_tool("verify_capsule", {"capsule": "r1"})))
        finally:
            late.release.set()
        assert late.finished.wait(PROMPTLY)
        deadline = time.monotonic() + PROMPTLY
        while "mcp_evidence_late_tool_failed" not in caplog.text and time.monotonic() < deadline:
            time.sleep(0.01)
        assert _wait_until_not_busy(server)["isError"] is False
    assert result["structuredContent"]["error"]["code"] == CALL_TIMEOUT
    assert caplog.text.count("mcp_evidence_late_tool_failed") == 1
    assert "OSError" in caplog.text
    assert "PRIVATE" not in caplog.text and "/very/secret" not in caplog.text


def test_a_late_refusal_is_not_logged_as_a_failure(
    monkeypatch: pytest.MonkeyPatch, runs: Path, caplog: pytest.LogCaptureFixture
) -> None:
    from novafabric.mcp.evidence_tools import EvidenceToolError

    write_capsule(runs, "r1")
    late = _Gate(failure=EvidenceToolError("capsule_not_found", "no such capsule"))
    monkeypatch.setattr(EvidenceScope, "verify_capsule", late.verify)
    server = _server(runs)
    with caplog.at_level("WARNING", logger=evidence_server.__name__):
        try:
            server.handle_message(_tool("verify_capsule", {"capsule": "r1"}))
        finally:
            late.release.set()
        assert late.finished.wait(PROMPTLY)
        assert _wait_until_not_busy(server)["isError"] is False
    assert "mcp_evidence_late_tool_failed" not in caplog.text


def test_a_call_under_the_limit_is_unchanged(runs: Path) -> None:
    write_capsule(runs, "r1")
    result = _result(_server(runs, call_timeout=30).handle_message(_tool("list_capsules", {})))
    assert result["isError"] is False
    assert [c["capsule"] for c in result["structuredContent"]["capsules"]] == ["r1"]


def test_a_failure_inside_the_worker_still_fails_closed(
    monkeypatch: pytest.MonkeyPatch, runs: Path
) -> None:
    write_capsule(runs, "r1")

    def boom(*_: object) -> None:
        raise OSError("disk on fire")

    monkeypatch.setattr(EvidenceScope, "verify_capsule", boom)
    result = _result(_server(runs).handle_message(_tool("verify_capsule", {"capsule": "r1"})))
    assert result["isError"] is True
    assert result["structuredContent"]["error"]["code"] == "internal_error"
    assert "disk on fire" not in result["content"][0]["text"]


# -- slow input through the stdio loop (#245) --------------------------------


def test_a_slow_capsule_read_times_out_and_the_stdio_session_ends_at_eof(
    monkeypatch: pytest.MonkeyPatch,
    runs: Path,
    sealed: Callable[[Path, str], Path],
) -> None:
    """The real tool, with the seal verifier blocked as a slow disk would block it."""
    sealed(runs, "slow")
    import novafabric.trust.novaseal.capsule_verify as capsule_verify

    blocked = _Gate()
    monkeypatch.setattr(capsule_verify, "verify_capsule", blocked.verify)
    lines = [
        _rpc("initialize", {"protocolVersion": "2025-11-25"}, req_id=1),
        _tool("verify_capsule", {"capsule": "slow"}, req_id=2),
        _rpc("ping", req_id=3),
        _tool("list_capsules", {}, req_id=4),
    ]
    data = "".join(json.dumps(line) + "\n" for line in lines).encode()
    out = io.BytesIO()
    try:
        assert (
            serve(EvidenceScope.from_paths([runs]), io.BytesIO(data), out, call_timeout=LIMIT) == 0
        )
    finally:
        blocked.release.set()
    responses = [json.loads(line) for line in out.getvalue().splitlines()]
    assert [r["id"] for r in responses] == [1, 2, 3, 4]
    assert responses[1]["result"]["structuredContent"]["error"]["code"] == CALL_TIMEOUT
    assert responses[2]["result"] == {}
    assert responses[3]["result"]["structuredContent"]["error"]["code"] == SERVER_BUSY
    assert blocked.finished.wait(PROMPTLY)


# -- configuration -----------------------------------------------------------


@pytest.mark.parametrize(
    "value", [0, -1, MAX_CALL_TIMEOUT_SECONDS + 1, float("nan"), float("inf"), 10**400, True, "5"]
)
def test_the_server_refuses_an_unusable_limit(runs: Path, value: Any) -> None:
    with pytest.raises(ValueError, match="call_timeout"):
        EvidenceServer(EvidenceScope.from_paths([runs]), call_timeout=value)


def test_the_default_limit(runs: Path) -> None:
    assert (
        EvidenceServer(EvidenceScope.from_paths([runs])).call_timeout
        == DEFAULT_CALL_TIMEOUT_SECONDS
    )
    assert 0 < DEFAULT_CALL_TIMEOUT_SECONDS <= MAX_CALL_TIMEOUT_SECONDS


@pytest.mark.parametrize("value", ["0", "-5", "abc", "nan", "inf", "3601", ""])
def test_main_refuses_an_unusable_call_timeout(
    runs: Path, value: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as info:
        evidence_server.main(["--scope", str(runs), "--call-timeout", value])
    assert info.value.code == 2
    assert "--call-timeout" in capsys.readouterr().err


def test_main_hands_the_call_timeout_to_the_server(
    monkeypatch: pytest.MonkeyPatch, runs: Path
) -> None:
    seen: dict[str, object] = {}

    def fake_serve(scope: EvidenceScope, stdin: object, stdout: object, **kwargs: object) -> int:
        seen.update(kwargs)
        return 0

    monkeypatch.setattr(evidence_server, "serve", fake_serve)
    assert evidence_server.main(["--scope", str(runs), "--call-timeout", "2.5"]) == 0
    assert seen == {"call_timeout": 2.5}
    seen.clear()
    assert evidence_server.main(["--scope", str(runs)]) == 0
    assert seen == {"call_timeout": DEFAULT_CALL_TIMEOUT_SECONDS}
