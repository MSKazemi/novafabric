"""``nova evidence k8s-audit`` over a synthetic audit log, trace and capsule."""

from __future__ import annotations

import json
import os
import re
import socket
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.capture._run_lock import lock_path
from novafabric.cli.main import app
from novafabric.evidence.signing import generate_keypair

TRACE = "0af7651916cd43dd8448eb211c80319c"
CALL_SPAN = "b7ad6b7169203331"
API_SPAN = "53995c3f42cd8ad8"
AUDIT_ID = "11111111-1111-4111-8111-111111111111"
_ANSI = re.compile(r"\x1b\[[0-9;]*m")

runner = CliRunner()


def _inputs(tmp_path: Path, *, decision: str = "allow") -> dict[str, Path]:
    private, public = generate_keypair(tmp_path / "keys")
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    params: dict[str, Any] = {
        "name": "pods_get",
        "_meta": {"traceparent": f"00-{TRACE}-{CALL_SPAN}-01"},
    }
    call = {
        "tool_call_id": "call-1",
        "tool_name": "pods_get",
        "mcp": {"method": "tools/call", "envelope": {"params": params}},
    }
    (capsule / "tool-calls.jsonl").write_text(json.dumps(call) + "\n", encoding="utf-8")
    event = {
        "apiVersion": "audit.k8s.io/v1",
        "kind": "Event",
        "auditID": AUDIT_ID,
        "stage": "ResponseComplete",
        "verb": "get",
        "user": {"username": "system:serviceaccount:agents:mcp-server"},
        "objectRef": {"resource": "pods", "namespace": "agents", "name": "web"},
        "responseStatus": {"code": 200},
        "annotations": {"authorization.k8s.io/decision": decision},
    }
    audit = tmp_path / "audit.jsonl"
    audit.write_text(json.dumps(event) + "\n", encoding="utf-8")
    spans = [
        {"traceId": TRACE, "spanId": CALL_SPAN, "name": "call"},
        {
            "traceId": TRACE,
            "spanId": API_SPAN,
            "parentSpanId": CALL_SPAN,
            "name": "api",
            "attributes": [{"key": "k8s.audit.id", "value": {"stringValue": AUDIT_ID}}],
        },
    ]
    otlp = tmp_path / "otlp.json"
    otlp.write_text(
        json.dumps({"resourceSpans": [{"scopeSpans": [{"spans": spans}]}]}), encoding="utf-8"
    )
    return {
        "private": private,
        "public": public,
        "capsule": capsule,
        "audit": audit,
        "otlp": otlp,
        "statement": tmp_path / "statement.json",
    }


def _run(*args: object) -> Any:
    return runner.invoke(app, ["evidence", "k8s-audit", *(str(a) for a in args)])


def _import(p: dict[str, Path], output: Path | None = None) -> Any:
    return _run(
        "import", "--audit", p["audit"], "--otlp", p["otlp"], "--namespace", "agents",
        "--key", p["private"], "--output", output or p["statement"],
    )  # fmt: skip


def _sources(p: dict[str, Path]) -> list[object]:
    return ["--pubkey", p["public"], "--audit", p["audit"], "--otlp", p["otlp"]]


def _bind(p: dict[str, Path], *extra: object) -> Any:
    return _run("bind", p["capsule"], "--statement", p["statement"], *_sources(p), *extra)


def test_import_verify_and_bind(tmp_path: Path) -> None:
    p = _inputs(tmp_path)
    before = sorted((f.name, f.read_bytes()) for f in p["capsule"].iterdir())
    assert _import(p).exit_code == 0
    assert _run("verify", p["statement"], *_sources(p)).exit_code == 0

    report_path = tmp_path / "report.json"
    result = _bind(p, "--output", report_path)
    assert result.exit_code == 0, result.output
    (call,) = json.loads(report_path.read_text(encoding="utf-8"))["calls"]
    assert (call["correlation"], call["authorization"]) == ("linked", "allowed")
    assert call["requests"][0]["audit_id"] == AUDIT_ID
    printed = _bind(p)
    assert json.loads(printed.stdout)["calls"] == [call]
    assert sorted((f.name, f.read_bytes()) for f in p["capsule"].iterdir()) == before


def test_denied_request_exits_1(tmp_path: Path) -> None:
    p = _inputs(tmp_path, decision="forbid")
    assert _import(p).exit_code == 0
    assert _bind(p).exit_code == 1


def test_unverifiable_is_unknown_and_changed_source_invalid(tmp_path: Path) -> None:
    p = _inputs(tmp_path)
    assert _import(p).exit_code == 0
    assert _run("verify", p["statement"]).exit_code == 3
    unpinned = _run("bind", p["capsule"], "--statement", p["statement"])
    assert unpinned.exit_code == 3
    assert json.loads(unpinned.stdout)["calls"][0]["correlation"] == "unknown"
    p["audit"].write_text(p["audit"].read_text(encoding="utf-8") * 2, encoding="utf-8")
    assert _run("verify", p["statement"], *_sources(p)).exit_code == 1
    assert _bind(p).exit_code == 1


def test_unusable_input_and_unsafe_output_write_nothing(tmp_path: Path) -> None:
    p = _inputs(tmp_path)
    audit_bytes = p["audit"].read_bytes()
    assert _import(p, output=p["audit"]).exit_code == 2
    assert p["audit"].read_bytes() == audit_bytes
    missing = dict(p, audit=tmp_path / "absent.jsonl")
    assert _import(missing).exit_code == 2
    assert not p["statement"].exists()

    assert _import(p).exit_code == 0
    inside = p["capsule"] / "report.json"
    assert _bind(p, "--output", inside).exit_code == 2
    assert not inside.exists()
    statement_bytes = p["statement"].read_bytes()
    assert _bind(p, "--output", p["statement"]).exit_code == 2
    assert p["statement"].read_bytes() == statement_bytes
    (p["capsule"] / "tool-calls.jsonl").unlink()
    assert _bind(p).exit_code == 2
    p["statement"].write_text("not json", encoding="utf-8")
    assert _run("verify", p["statement"]).exit_code == 2


def test_bind_never_replaces_a_capsule_file_through_a_hard_link(tmp_path: Path) -> None:
    p = _inputs(tmp_path)
    assert _import(p).exit_code == 0
    recorded = p["capsule"] / "tool-calls.jsonl"
    before = recorded.read_bytes()
    link = tmp_path / "report.json"
    os.link(recorded, link)
    assert _bind(p, "--output", link).exit_code == 2
    assert recorded.read_bytes() == before


def test_bind_refuses_a_capture_that_was_never_redacted(tmp_path: Path) -> None:
    p = _inputs(tmp_path)
    assert _import(p).exit_code == 0
    lock_path(tmp_path, p["capsule"].name).write_text("", encoding="utf-8")
    result = _bind(p)
    assert result.exit_code == 2
    assert "nova doctor --recover" in " ".join(result.output.split())
    assert "pods_get" not in result.output


def test_verify_json_states_the_result_and_keeps_the_exit_code(tmp_path: Path) -> None:
    p = _inputs(tmp_path)
    assert _import(p).exit_code == 0

    def verify(*extra: object) -> tuple[int, dict[str, Any]]:
        result = _run("verify", p["statement"], *extra, "--json")
        return result.exit_code, json.loads(result.stdout)

    code, record = verify(*_sources(p))
    assert (code, record["check"], record["reasons"]) == (0, "consistent", [])
    assert record["scope"]["namespaces"]
    assert record["scope"]["since"] is None and record["scope"]["until"] is None
    code, record = verify()
    assert (code, record["check"]) == (3, "unknown")
    assert record["reasons"]
    p["audit"].write_text(p["audit"].read_text(encoding="utf-8") * 2, encoding="utf-8")
    code, record = verify(*_sources(p))
    assert (code, record["check"]) == (1, "invalid")
    assert record["reasons"]
    assert "scope" not in record


def test_a_ranged_statement_does_not_read_like_a_full_one(tmp_path: Path) -> None:
    p = _inputs(tmp_path)
    event = json.loads(p["audit"].read_text(encoding="utf-8"))
    event["requestReceivedTimestamp"] = "2026-01-01T00:00:00Z"
    p["audit"].write_text(json.dumps(event) + "\n", encoding="utf-8")
    ranged = _run(
        "import", "--audit", p["audit"], "--otlp", p["otlp"], "--namespace", "agents",
        "--key", p["private"], "--output", p["statement"], "--since", "2999-01-01T00:00:00Z",
    )  # fmt: skip
    assert p["statement"].exists(), ranged.output
    result = _run("verify", p["statement"], *_sources(p), "--json")
    scope = json.loads(result.stdout)["scope"]
    assert scope["since"] == "2999-01-01T00:00:00+00:00"
    assert scope["out_of_range_events"] > 0
    text = " ".join(_run("verify", p["statement"], *_sources(p)).output.split())
    assert "from 2999-01-01T00:00:00+00:00" in text
    assert f"{scope['out_of_range_events']} outside the range" in text


def test_bind_does_not_allow_another_user_than_expected(tmp_path: Path) -> None:
    p = _inputs(tmp_path)
    assert _import(p).exit_code == 0
    result = _bind(p, "--expected-user", "system:serviceaccount:agents:someone-else")
    assert result.exit_code == 3
    (call,) = json.loads(result.stdout)["calls"]
    assert call["authorization"] == "unknown"
    assert "unexpected_user" in call["reasons"]
    expected = _bind(p, "--expected-user", "system:serviceaccount:agents:mcp-server")
    assert expected.exit_code == 0


def test_bind_of_a_capsule_without_tool_calls_is_not_a_pass(tmp_path: Path) -> None:
    p = _inputs(tmp_path)
    assert _import(p).exit_code == 0
    (p["capsule"] / "tool-calls.jsonl").write_text("", encoding="utf-8")
    result = _bind(p)
    assert result.exit_code == 3
    assert json.loads(result.stdout)["calls"] == []


@pytest.mark.parametrize(
    ("command", "options"),
    [
        ("import", ("--audit", "--namespace", "--key", "--since", "--until")),
        ("verify", ("--pubkey", "--audit", "--otlp", "--json")),
        ("bind", ("--statement", "--expected-user", "--output")),
    ],
)
def test_help_names_the_options(command: str, options: tuple[str, ...]) -> None:
    result = runner.invoke(
        app, ["evidence", "k8s-audit", command, "--help"], env={"COLUMNS": "200"}
    )
    assert result.exit_code == 0
    text = _ANSI.sub("", result.output)
    for option in options:
        assert option in text


def test_import_verify_and_bind_need_no_network_and_keep_secrets_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A disconnected site runs all three, and a secret in the audit log stays there."""
    p = _inputs(tmp_path)
    marker = "s3cr3t-" + "bearer-value"
    event = json.loads(p["audit"].read_text(encoding="utf-8"))
    event["requestObject"] = {"kind": "Secret", "data": {"token": marker}}
    event["responseObject"] = event["requestObject"]
    event["user"]["extra"] = {"authorization": [marker]}
    p["audit"].write_text(json.dumps(event) + "\n", encoding="utf-8")

    def refuse(*_: object, **__: object) -> None:
        raise AssertionError("an outbound connection was attempted")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)

    report_path = tmp_path / "report.json"
    results = [
        _import(p),
        _run("verify", p["statement"], *_sources(p)),
        _bind(p, "--output", report_path),
    ]

    assert [r.exit_code for r in results] == [0, 0, 0], [r.output for r in results]
    written = [p["statement"], report_path]
    assert not any(marker in r.output for r in results)
    assert not any(marker in path.read_text(encoding="utf-8") for path in written)

