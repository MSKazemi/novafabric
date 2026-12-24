"""``nova api-proxy`` / ``nova mcp-proxy``: a bad span id, a port in use, a file that cannot run."""

from __future__ import annotations

import json
import socket
from collections.abc import Iterator
from importlib.resources import files
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.proxy.api_proxy import ApiProxy

runner = CliRunner()

_API = ["api-proxy", "--upstream-url", "http://127.0.0.1:9"]


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home" / "nf"))
    monkeypatch.delenv("NOVAFABRIC_SPAN_ID", raising=False)
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    monkeypatch.chdir(tmp_path)


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The parent span id of every proxy that started, instead of a listener."""
    spans: list[str] = []

    def run(self: ApiProxy) -> int:
        spans.append(self._parent_span_id)
        return 0

    monkeypatch.setattr(ApiProxy, "run", run)
    return spans


@pytest.fixture
def used_port() -> Iterator[int]:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        yield listener.getsockname()[1]


def test_api_proxy_refuses_a_span_id_the_schema_refuses(
    started: list[str], tmp_path: Path
) -> None:
    result = runner.invoke(app, [*_API, "--span-id", "not-a-span"])
    assert result.exit_code == 2, result.output
    assert started == []
    assert not (tmp_path / ".novafabric").exists()  # no empty capsule left behind


def test_api_proxy_refuses_a_bad_span_id_from_the_environment(
    started: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_SPAN_ID", "zz")
    result = runner.invoke(app, _API)
    assert result.exit_code == 2, result.output
    assert started == []


def test_api_proxy_lowers_an_upper_case_span_id(started: list[str]) -> None:
    result = runner.invoke(app, [*_API, "--span-id", "AABBCCDDEEFF0011"])
    assert result.exit_code == 0, result.output
    assert started == ["aabbccddeeff0011"]


def test_the_model_call_schema_still_has_that_rule() -> None:
    text = (files("novafabric") / "schemas" / "model-call.schema.json").read_text("utf-8")
    assert json.loads(text)["$defs"]["SpanId"]["pattern"] == "^[0-9a-f]{16}$"


def test_api_proxy_reports_a_port_in_use(used_port: int) -> None:
    result = runner.invoke(app, [*_API, "--listen", f"127.0.0.1:{used_port}"])
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert f"cannot listen on 127.0.0.1:{used_port}" in result.output


def test_mcp_proxy_reports_an_upstream_the_system_cannot_run(tmp_path: Path) -> None:
    server = tmp_path / "server"
    server.write_bytes(b"\x00\x01 not a program")
    server.chmod(0o755)
    result = runner.invoke(app, ["mcp-proxy", "--", str(server)])
    assert result.exit_code == 126, result.output
    assert "cannot start the upstream MCP server" in result.output
