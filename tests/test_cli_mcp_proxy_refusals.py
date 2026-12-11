"""``nova mcp-proxy`` refuses bad arguments before creating a capsule, and reports
an upstream it cannot start or a port it cannot bind without a traceback.

Before: a bad ``--span-id`` was written into every record (the tool-call schema
requires 16 lowercase hex, so the whole session failed validation); a refused
HTTP-mode invocation left an empty capsule behind, in the store root when
``NOVAFABRIC_CAPSULE_DIR`` named one; ``--upstream-url`` without a scheme,
``--capsule-dir .``, a missing upstream command and a taken port all ended in a
traceback.
"""
from __future__ import annotations

import json
import re
import socket
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()

# Answers initialize and tools/call, like the fake server in test_cli_mcp_proxy.py.
_FAKE_SERVER_SCRIPT = r"""
import json, sys
for line in sys.stdin:
    msg = json.loads(line)
    if msg.get("id") is None:
        continue
    if msg.get("method") == "initialize":
        result = {"protocolVersion": "2024-11-05",
                  "serverInfo": {"name": "fake-fs", "version": "9.9.9"}}
    else:
        result = {"content": [{"type": "text", "text": "ok"}]}
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}) + "\n")
    sys.stdout.flush()
"""


def _client_input() -> str:
    return "".join(
        json.dumps(m) + "\n"
        for m in (
            {"jsonrpc": "2.0", "id": "1", "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": "2", "method": "tools/call",
             "params": {"name": "ping", "arguments": {}}},
        )
    )


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A capsule store root named by NOVAFABRIC_CAPSULE_DIR, outside any capture."""
    root = tmp_path / "capsules"
    root.mkdir()
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(root))
    monkeypatch.delenv("NOVAFABRIC_SPAN_ID", raising=False)
    return root


def _usage_error(result) -> None:  # type: ignore[no-untyped-def]
    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit), result.exception


def _flat(text: str) -> str:
    """*text* with Rich's error-panel borders and line wrapping folded to spaces."""
    return re.sub(r"[\s│╭╮╰╯─]+", " ", text)


# ── --span-id ────────────────────────────────────────────────────────────────


def test_a_span_id_that_is_not_16_hex_is_refused_before_a_capsule_exists(
    tmp_path: Path,
) -> None:
    target = tmp_path / "cap"
    result = runner.invoke(
        app,
        ["mcp-proxy", "--capsule-dir", str(target), "--span-id", "not-a-span",
         "--", sys.executable, "-c", _FAKE_SERVER_SCRIPT],
        input=_client_input(),
    )
    _usage_error(result)
    assert "16 hex" in _flat(result.output)
    assert not target.exists()


def test_a_bad_span_id_in_the_environment_is_refused_and_named(store: Path) -> None:
    result = runner.invoke(
        app,
        ["mcp-proxy", "--", sys.executable, "-c", _FAKE_SERVER_SCRIPT],
        input=_client_input(),
        env={"NOVAFABRIC_SPAN_ID": "abc"},
    )
    _usage_error(result)
    assert "NOVAFABRIC_SPAN_ID" in result.output
    assert list(store.iterdir()) == []


def test_an_upper_case_span_id_is_recorded_lower_case(tmp_path: Path) -> None:
    target = tmp_path / "cap"
    result = runner.invoke(
        app,
        ["mcp-proxy", "--capsule-dir", str(target), "--span-id", "AABBCCDDEEFF0011",
         "--", sys.executable, "-c", _FAKE_SERVER_SCRIPT],
        input=_client_input(),
    )
    assert result.exit_code == 0, result.output
    records = [json.loads(x) for x in (target / "tool-calls.jsonl").read_text().splitlines()]
    assert [r["parent_span_id"] for r in records] == ["aabbccddeeff0011"]


def test_no_span_id_anywhere_still_records_with_zeros(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("NOVAFABRIC_SPAN_ID", raising=False)
    target = tmp_path / "cap"
    result = runner.invoke(
        app,
        ["mcp-proxy", "--capsule-dir", str(target),
         "--", sys.executable, "-c", _FAKE_SERVER_SCRIPT],
        input=_client_input(),
    )
    assert result.exit_code == 0, result.output
    records = [json.loads(x) for x in (target / "tool-calls.jsonl").read_text().splitlines()]
    assert [r["parent_span_id"] for r in records] == ["0" * 16]


# ── HTTP-mode arguments ─────────────────────────────────────────────────────


def test_listen_without_upstream_url_leaves_no_capsule_in_the_store(store: Path) -> None:
    result = runner.invoke(app, ["mcp-proxy", "--listen", "127.0.0.1:8765"])
    _usage_error(result)
    assert list(store.iterdir()) == []


def test_listen_with_a_command_leaves_no_capsule_in_the_store(store: Path) -> None:
    result = runner.invoke(
        app,
        ["mcp-proxy", "--listen", "127.0.0.1:8765",
         "--upstream-url", "http://127.0.0.1:9/mcp", "--", "echo"],
    )
    _usage_error(result)
    assert list(store.iterdir()) == []


def test_a_bad_listen_port_leaves_no_capsule_in_the_store(store: Path) -> None:
    result = runner.invoke(
        app,
        ["mcp-proxy", "--listen", "127.0.0.1:99999", "--upstream-url", "http://h/mcp"],
    )
    _usage_error(result)
    assert list(store.iterdir()) == []


def test_an_upstream_url_without_a_scheme_is_a_usage_error_not_a_traceback(
    store: Path,
) -> None:
    result = runner.invoke(
        app,
        ["mcp-proxy", "--listen", "127.0.0.1:8765", "--upstream-url", "localhost:9000/mcp"],
    )
    _usage_error(result)
    assert "http://" in result.output
    assert list(store.iterdir()) == []


def test_a_taken_port_is_reported_without_a_traceback(tmp_path: Path) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as held:
        held.bind(("127.0.0.1", 0))
        held.listen(1)
        port = held.getsockname()[1]
        result = runner.invoke(
            app,
            ["mcp-proxy", "--capsule-dir", str(tmp_path / "cap"),
             "--listen", f"127.0.0.1:{port}", "--upstream-url", "http://127.0.0.1:9/mcp"],
        )
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert f"cannot listen on 127.0.0.1:{port}" in result.stderr


# ── capsule directory ───────────────────────────────────────────────────────


@pytest.mark.parametrize("spec", [".", ".."])
def test_a_capsule_dir_with_no_capsule_name_is_a_usage_error(
    spec: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    work = tmp_path / "a" / "b"
    work.mkdir(parents=True)
    monkeypatch.chdir(work)
    result = runner.invoke(
        app, ["mcp-proxy", "--capsule-dir", spec, "--", sys.executable, "-c", "pass"],
    )
    _usage_error(result)
    assert "does not name a capsule directory" in _flat(result.output)
    assert not (work / "tool-calls.jsonl").exists()


def test_a_capsule_dir_that_is_a_file_is_reported_without_a_traceback(
    tmp_path: Path,
) -> None:
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x")
    result = runner.invoke(
        app,
        ["mcp-proxy", "--capsule-dir", str(blocker / "cap"),
         "--", sys.executable, "-c", "pass"],
    )
    _usage_error(result)
    assert "cannot open capsule" in result.stderr


# ── upstream command ────────────────────────────────────────────────────────


def test_an_upstream_that_does_not_exist_exits_127_without_a_traceback(
    tmp_path: Path,
) -> None:
    missing = str(tmp_path / "no-such-mcp-server")
    result = runner.invoke(
        app, ["mcp-proxy", "--capsule-dir", str(tmp_path / "cap"), "--", missing],
    )
    assert result.exit_code == 127, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert "cannot start the upstream MCP server" in result.stderr
    assert result.stdout == ""  # stdout is the MCP client's channel


def test_an_upstream_that_is_not_executable_exits_126(tmp_path: Path) -> None:
    script = tmp_path / "server.sh"
    script.write_text("#!/bin/sh\n")
    script.chmod(0o644)
    result = runner.invoke(
        app, ["mcp-proxy", "--capsule-dir", str(tmp_path / "cap"), "--", str(script)],
    )
    assert result.exit_code == 126, result.output
    assert isinstance(result.exception, SystemExit), result.exception
