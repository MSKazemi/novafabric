"""``nova mcp serve``: the CLI launch entry for the evidence server (issue #248, after PR #384).

The command is a thin launcher. It hands its arguments to
:func:`novafabric.mcp.evidence_server.main`, imports the server only when it
runs, and leaves stdout to JSON-RPC. ``python -m novafabric.mcp.evidence_server``
keeps working (``test_stdio_transport.py`` drives it).

No network, no LLM, no API key.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from _help_assert import assert_flag_in_help, strip_ansi
from typer.testing import CliRunner

from novafabric.cli.main import app

from .conftest import write_capsule

_SERVER_MODULE = "novafabric.mcp.evidence_server"
_INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-11-25",
        "capabilities": {},
        "clientInfo": {"name": "nova-mcp-serve-test", "version": "0"},
    },
}


def _isolated_env(home: Path) -> dict[str, str]:
    """A child environment with no ambient NovaFabric state and a throwaway HOME."""
    home.mkdir(parents=True, exist_ok=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith("NOVAFABRIC_")}
    env.update(
        {
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(home / ".config"),
            "XDG_DATA_HOME": str(home / ".local" / "share"),
            "XDG_CACHE_HOME": str(home / ".cache"),
            "NOVAFABRIC_HOME": str(home / ".novafabric"),
            "NOVAFABRIC_AUDIT_LOG_PATH": str(home / "audit.jsonl"),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )
    return env


def _nova(args: list[str], home: Path, stdin: bytes = b"") -> subprocess.CompletedProcess[bytes]:
    """Run the real ``nova`` CLI in a child process."""
    return subprocess.run(
        [sys.executable, "-m", "novafabric.cli.main", *args],
        input=stdin,
        capture_output=True,
        env=_isolated_env(home),
        timeout=120,
        check=False,
    )


def test_help_documents_the_command() -> None:
    result = CliRunner().invoke(app, ["mcp", "serve", "--help"], env={"COLUMNS": "200"})
    assert result.exit_code == 0, result.output
    assert_flag_in_help(result, "--scope")
    assert_flag_in_help(result, "--call-timeout")
    # Rich puts colour escapes inside words when colour is on (CI); compare the text a reader sees.
    text = " ".join(strip_ansi(result.output).split())
    assert "stdout carries protocol messages only" in text
    assert "python -m novafabric.mcp.evidence_server" in text
    # The launcher must not import the server for its help, so its numbers are
    # written out; keep them equal to the server's.
    from novafabric.mcp.evidence_server import (
        DEFAULT_CALL_TIMEOUT_SECONDS,
        MAX_CALL_TIMEOUT_SECONDS,
    )

    assert f"(default {DEFAULT_CALL_TIMEOUT_SECONDS:g}, at most {MAX_CALL_TIMEOUT_SECONDS:g})" in text


def test_short_and_long_help_flags_give_the_same_help() -> None:
    """`-h` is Typer's help too, never passed through to the server's argparse."""
    runner = CliRunner()
    env = {"COLUMNS": "200"}
    long_help = runner.invoke(app, ["mcp", "serve", "--help"], env=env)
    short_help = runner.invoke(app, ["mcp", "serve", "-h"], env=env)
    assert long_help.exit_code == 0, long_help.output
    assert short_help.exit_code == 0, short_help.output
    assert short_help.output == long_help.output
    flat = " ".join(strip_ansi(short_help.output).split())
    assert "mcp serve [OPTIONS]" in flat
    assert "[-h] --scope DIR" not in flat  # argparse's usage line never appears


def test_the_mcp_group_lists_serve() -> None:
    result = CliRunner().invoke(app, ["mcp", "--help"], env={"COLUMNS": "200"})
    assert result.exit_code == 0, result.output
    assert "serve" in strip_ansi(result.output)


def test_options_reach_the_server_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    """The launcher parses nothing itself: every argument goes to the server's main."""
    import novafabric.mcp.evidence_server as server

    seen: dict[str, object] = {}

    def fake_main(argv: list[str] | None = None, *, prog: str = "") -> int:
        seen["argv"] = argv
        seen["prog"] = prog
        return 0

    monkeypatch.setattr(server, "main", fake_main)
    result = CliRunner().invoke(app, ["mcp", "serve", "--scope", "/a", "--scope", "/b"])
    assert result.exit_code == 0, result.output
    assert seen == {"argv": ["--scope", "/a", "--scope", "/b"], "prog": "nova mcp serve"}
    result = CliRunner().invoke(app, ["mcp", "serve", "--scope", "/a", "--call-timeout", "abc"])
    assert result.exit_code == 0, result.output
    assert seen["argv"] == ["--scope", "/a", "--call-timeout", "abc"]


def test_an_unusable_call_timeout_is_refused_by_the_server_with_exit_2(
    tmp_path: Path, runs: Path
) -> None:
    proc = _nova(["mcp", "serve", "--scope", str(runs), "--call-timeout", "0"], tmp_path / "home")
    assert proc.returncode == 2
    assert proc.stdout == b""
    assert "--call-timeout" in proc.stderr.decode(errors="replace")


def test_a_missing_scope_is_refused_by_the_server_with_exit_2(tmp_path: Path) -> None:
    proc = _nova(["mcp", "serve"], tmp_path / "home")
    assert proc.returncode == 2
    assert proc.stdout == b""
    stderr = proc.stderr.decode(errors="replace")
    assert "--scope" in stderr
    assert "nova mcp serve" in stderr


def test_an_unusable_scope_exits_2_with_nothing_on_stdout(tmp_path: Path) -> None:
    proc = _nova(["mcp", "serve", "--scope", str(tmp_path / "missing")], tmp_path / "home")
    assert proc.returncode == 2
    assert proc.stdout == b""
    assert "not a directory" in proc.stderr.decode(errors="replace")


def test_an_unknown_option_is_refused_by_the_server(tmp_path: Path, runs: Path) -> None:
    proc = _nova(["mcp", "serve", "--scope", str(runs), "--no-such-flag"], tmp_path / "home")
    assert proc.returncode == 2
    assert proc.stdout == b""
    assert "--no-such-flag" in proc.stderr.decode(errors="replace")


@pytest.mark.timeout(180)
def test_stdio_initialize_answers_json_rpc_only_and_exits_cleanly(
    tmp_path: Path, runs: Path
) -> None:
    write_capsule(runs, "plain")
    home = tmp_path / "home"
    proc = _nova(
        ["mcp", "serve", "--scope", str(runs)],
        home,
        stdin=(json.dumps(_INITIALIZE) + "\n").encode(),
    )
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")

    lines = proc.stdout.decode("ascii").splitlines()
    assert len(lines) == 1, f"stdout must carry the one JSON-RPC response only: {lines!r}"
    response = json.loads(lines[0])
    assert response["jsonrpc"] == "2.0"
    assert response["id"] == 1
    assert "error" not in response
    assert response["result"]["serverInfo"]["name"] == "novafabric-evidence"
    assert response["result"]["protocolVersion"] == "2025-11-25"
    # The launcher writes nothing: no audit log, no NovaFabric home.
    assert not (home / "audit.jsonl").exists()
    assert not (home / ".novafabric").exists()


@pytest.mark.parametrize("args", [["--help"], ["mcp", "--help"]])
def test_help_does_not_import_the_server(tmp_path: Path, args: list[str]) -> None:
    """The server is imported lazily, so `nova --help` never pays for it."""
    code = (
        "import sys\n"
        "from novafabric.cli.main import app\n"
        "try:\n"
        f"    app({args!r}, prog_name='nova')\n"
        "except SystemExit:\n"
        "    pass\n"
        f"sys.stderr.write('LOADED=' + str({_SERVER_MODULE!r} in sys.modules))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        env=_isolated_env(tmp_path / "home"),
        timeout=120,
        check=False,
    )
    stderr = proc.stderr.decode(errors="replace")
    assert "LOADED=False" in stderr, stderr
