"""``nova diff`` compares a generic-wire call's recorded request and reply (issue #490).

A generic-wire record (ADR-0324) has no parsed ``gen_ai.response.choices``: the reply is
the recorded HTTP body and the request a body digest. ``nova diff`` compared only
``choices`` (``[]`` on both sides), so two runs that got different replies printed
"No differences found." and ``--assert-no-regressions`` exited 0.

Acceptance criteria:

* A different reply (JSON body or event stream) → the pair is changed, response_changed.
* Fields that differ on every call (id, created, usage, fingerprints) → not a change.
* A different request body (its recorded digest) → request_changed.
* A recorded reply on one side and none on the other → changed (cannot be shown equal).
* End to end: two real captures against a fake provider whose reply differs →
  ``nova diff --assert-no-regressions`` exits 1; the same reply → exit 0.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.capture.hooks._wire_body import request_key
from novafabric.cli.main import app
from novafabric.diff._engine import DiffEngine

runner = CliRunner()
URL = "http://127.0.0.1:18765/v1/chat/completions"


def _chat(content: str, *, rid: str = "x1", created: int = 1, tokens: int = 2) -> str:
    return json.dumps(
        {
            "id": rid,
            "object": "chat.completion",
            "created": created,
            "model": "fake",
            "choices": [
                {"index": 0, "message": {"role": "assistant", "content": content},
                 "finish_reason": "stop"}
            ],
            "usage": {"prompt_tokens": 1, "completion_tokens": tokens, "total_tokens": tokens + 1},
        }
    )


def _wire(
    body: str,
    *,
    request_body: str = '{"model":"fake","messages":[{"role":"user","content":"q"}]}',
    content_type: str = "application/json",
    recorded: bool = True,
) -> dict[str, Any]:
    ext: dict[str, Any] = {
        "io.novafabric.api_surface": "generic-wire",
        "io.novafabric.wire.request": request_key("POST", URL, request_body),
    }
    if recorded:
        ext["io.novafabric.wire.response"] = {
            "v": 1, "status": 200, "reason": "OK", "headers": [["content-type", content_type]],
            "streamed": False, "complete": True, "bytes": len(body), "chunks": [body],
        }
    else:
        ext["io.novafabric.response_not_recorded"] = "wire responses are switched off"
    return {
        "model_call_id": "m1",
        "parent_span_id": "root",
        "gen_ai.system": "openai",
        "gen_ai.request.model": "fake",
        "gen_ai.response.choices": [],
        "extensions": ext,
    }


def _capsule(root: Path, run_id: str, *calls: dict[str, Any]) -> Path:
    d = root / run_id
    (d / "outputs").mkdir(parents=True)
    (d / "capsule.yaml").write_text(f"run_id: {run_id}\nstatus: success\n")
    (d / "model-calls.jsonl").write_text("".join(json.dumps(c) + "\n" for c in calls))
    (d / "tool-calls.jsonl").write_text("")
    return d


def _pair(tmp_path: Path, a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    report = DiffEngine().compare(_capsule(tmp_path, "run-a", a), _capsule(tmp_path, "run-b", b))
    assert len(report.model_call_pairs) == 1, report.model_call_pairs
    return report.model_call_pairs[0]


def test_a_different_reply_is_a_changed_response(tmp_path: Path) -> None:
    pair = _pair(tmp_path, _wire(_chat("yes")), _wire(_chat("no")))
    assert pair["changed"] is True
    assert pair["response_changed"] is True
    assert pair["request_changed"] is False


def test_per_call_fields_are_not_a_change(tmp_path: Path) -> None:
    a = _wire(_chat("same", rid="chatcmpl-1", created=100, tokens=2))
    b = _wire(_chat("same", rid="chatcmpl-2", created=200, tokens=7))
    pair = _pair(tmp_path, a, b)
    assert pair["changed"] is False, pair


def test_a_different_streamed_reply_is_a_change(tmp_path: Path) -> None:
    def sse(word: str, rid: str) -> str:
        delta = {"id": rid, "created": 1, "choices": [{"delta": {"content": word}}]}
        return f"data: {json.dumps(delta)}\n\ndata: [DONE]\n\n"

    same = _pair(
        tmp_path,
        _wire(sse("hi", "a"), content_type="text/event-stream"),
        _wire(sse("hi", "b"), content_type="text/event-stream"),
    )
    assert same["changed"] is False, same
    other = DiffEngine().compare(
        _capsule(tmp_path, "s-a", _wire(sse("hi", "a"), content_type="text/event-stream")),
        _capsule(tmp_path, "s-b", _wire(sse("bye", "a"), content_type="text/event-stream")),
    ).model_call_pairs[0]
    assert other["response_changed"] is True


def test_a_non_json_reply_is_compared_as_text(tmp_path: Path) -> None:
    pair = _pair(
        tmp_path,
        _wire("plain one", content_type="text/plain"),
        _wire("plain two", content_type="text/plain"),
    )
    assert pair["response_changed"] is True


def _deep_sse(leaf: str, depth: int = 5000) -> str:
    # Deeper than the Python recursion limit: json.loads or _strip raises RecursionError,
    # which the SSE path did not catch, so `nova diff` crashed with a traceback.
    return f"data: {'[' * depth}{json.dumps(leaf)}{']' * depth}\n\ndata: [DONE]\n\n"


def test_a_deeply_nested_stream_event_is_compared_as_text(tmp_path: Path) -> None:
    same = _pair(
        tmp_path,
        _wire(_deep_sse("x"), content_type="text/event-stream"),
        _wire(_deep_sse("x"), content_type="text/event-stream"),
    )
    assert same["changed"] is False, same
    other = DiffEngine().compare(
        _capsule(tmp_path, "d-a", _wire(_deep_sse("x"), content_type="text/event-stream")),
        _capsule(tmp_path, "d-b", _wire(_deep_sse("y"), content_type="text/event-stream")),
    ).model_call_pairs[0]
    assert other["response_changed"] is True


def test_a_shallow_stream_event_is_still_stripped(tmp_path: Path) -> None:
    # Edge: the fallback is for unparseable depth only; a normal event still drops its id.
    def sse(rid: str) -> str:
        return f"data: {json.dumps({'id': rid, 'v': [[['ok']]]})}\n\n"

    pair = _pair(
        tmp_path,
        _wire(sse("a"), content_type="text/event-stream"),
        _wire(sse("b"), content_type="text/event-stream"),
    )
    assert pair["changed"] is False, pair


def test_assert_no_regressions_on_a_deep_stream_exits_cleanly(tmp_path: Path) -> None:
    a = _capsule(tmp_path, "dc-a", _wire(_deep_sse("x"), content_type="text/event-stream"))
    b = _capsule(tmp_path, "dc-b", _wire(_deep_sse("y"), content_type="text/event-stream"))
    result = runner.invoke(app, ["diff", str(a), str(b), "--assert-no-regressions"])
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit)


def test_a_different_request_body_is_a_changed_request(tmp_path: Path) -> None:
    a = _wire(_chat("x"), request_body='{"model":"fake","messages":[{"role":"user","content":"q"}]}')
    b = _wire(_chat("x"), request_body='{"model":"fake","messages":[{"role":"user","content":"r"}]}')
    pair = _pair(tmp_path, a, b)
    assert pair["request_changed"] is True
    assert pair["changed"] is True


def test_a_reply_recorded_on_one_side_only_is_a_change(tmp_path: Path) -> None:
    pair = _pair(tmp_path, _wire(_chat("x")), _wire(_chat("x"), recorded=False))
    assert pair["response_changed"] is True


def test_two_unrecorded_replies_compare_as_before(tmp_path: Path) -> None:
    pair = _pair(tmp_path, _wire("", recorded=False), _wire("", recorded=False))
    assert pair["changed"] is False


def test_assert_no_regressions_fails_on_a_changed_reply(tmp_path: Path) -> None:
    a = _capsule(tmp_path, "cli-a", _wire(_chat("yes")))
    b = _capsule(tmp_path, "cli-b", _wire(_chat("no")))
    result = runner.invoke(app, ["diff", str(a), str(b), "--assert-no-regressions"])
    assert result.exit_code == 1, result.output
    assert "No differences found" not in result.output


# ---------------------------------------------------------------------------
# End to end: the issue's scenario with real captures
# ---------------------------------------------------------------------------


@pytest.fixture
def wire_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    from _wire_agent import write_agent, write_registry  # tests/ is on pythonpath

    paths = {"agent": write_agent(tmp_path), "out": tmp_path / "out.json",
             "side": tmp_path / "side.log"}
    monkeypatch.setenv("NOVAFABRIC_URL_REGISTRY", str(write_registry(tmp_path)))
    monkeypatch.setenv("AGENT_OUT", str(paths["out"]))
    monkeypatch.setenv("AGENT_SIDE", str(paths["side"]))
    monkeypatch.setenv(
        "AGENT_PLAN", json.dumps([{"api": "mistral", "client": "httpx", "prompt": "q"}])
    )
    for var in ("FORCE_COLOR", "COLORTERM", "NOVAFABRIC_CAPTURE_WIRE_RESPONSES", "HTTP_PROXY",
                "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    return paths


def _capture(env: dict[str, Path], monkeypatch: pytest.MonkeyPatch, out: Path, answer: str) -> Path:
    monkeypatch.setenv("WIRE_CANNED", answer)
    result = runner.invoke(
        app, ["capture", "--output-dir", str(out), sys.executable, str(env["agent"])]
    )
    assert result.exit_code == 0, result.output
    (capsule,) = [p for p in out.iterdir() if (p / "capsule.yaml").exists()]
    return capsule


def test_two_captures_with_different_replies_fail_the_gate(
    tmp_path: Path, wire_env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    yes = _capture(wire_env, monkeypatch, tmp_path / "runs-yes", "yes")
    no = _capture(wire_env, monkeypatch, tmp_path / "runs-no", "no")
    yes_again = _capture(wire_env, monkeypatch, tmp_path / "runs-yes-2", "yes")
    changed = runner.invoke(app, ["diff", str(yes), str(no), "--assert-no-regressions"])
    assert changed.exit_code == 1, changed.output
    same = runner.invoke(app, ["diff", str(yes), str(yes_again), "--assert-no-regressions"])
    assert same.exit_code == 0, same.output
