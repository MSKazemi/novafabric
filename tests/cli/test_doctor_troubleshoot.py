"""``nova doctor --troubleshoot`` and the support-bundle file list shown before writing."""

from __future__ import annotations

import socket
import tarfile
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli import _troubleshoot
from novafabric.cli._troubleshoot import State
from novafabric.cli.main import app

runner = CliRunner()


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / ".nf"))
    for name in ("NOVAFABRIC_BACKEND", "NOVAFABRIC_POSTGRES_DSN", "NOVAFABRIC_SEAL_CONFIG"):
        monkeypatch.delenv(name, raising=False)


class _Health(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"ok": true}')

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def health_port() -> Iterator[int]:
    server = HTTPServer(("127.0.0.1", 0), _Health)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_port
    server.shutdown()
    server.server_close()
    thread.join()


def test_a_running_server_is_ok(health_port: int) -> None:
    assert _troubleshoot.check_server(health_port).state is State.OK


def test_no_server_is_absent_not_failed() -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    finding = _troubleshoot.check_server(port)
    assert finding.state is State.ABSENT
    assert "nova serve --experimental" in finding.next_step


def test_a_healthy_install_exits_0_and_repeats_no_path(tmp_path: Path) -> None:
    result = runner.invoke(app, ["doctor", "--troubleshoot"])
    assert result.exit_code == 0, result.output
    assert "dashboard token" in result.output
    assert str(tmp_path) not in result.output


def test_a_failed_check_exits_1_and_repeats_no_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", str(tmp_path / "private-name.yaml"))
    result = runner.invoke(app, ["doctor", "--troubleshoot"])
    assert result.exit_code == 1, result.output
    assert "FAILED" in result.output
    assert "private-name" not in result.output


def test_dry_run_lists_the_files_and_writes_nothing(tmp_path: Path) -> None:
    out = tmp_path / "made" / "bundle.tar.gz"
    result = runner.invoke(app, ["support-bundle", "--dry-run", "-o", str(out)])
    assert result.exit_code == 0, result.output
    assert "manifest.json" in result.output
    assert "Nothing was written." in result.output
    assert not out.parent.exists()


def test_a_confirmed_bundle_holds_exactly_the_listed_files(tmp_path: Path) -> None:
    out = tmp_path / "bundle.tar.gz"
    result = runner.invoke(app, ["support-bundle", "--confirm", "-o", str(out)], input="y\n")
    assert result.exit_code == 0, result.output
    listed = [
        line.split()[1] for line in result.output.splitlines() if line.startswith("  - ")
    ]
    with tarfile.open(out) as tar:
        assert tar.getnames() == listed


@pytest.mark.parametrize("answer", ["n\n", "\n", ""], ids=["no", "enter", "closed-input"])
def test_anything_but_yes_writes_nothing(tmp_path: Path, answer: str) -> None:
    out = tmp_path / "bundle.tar.gz"
    result = runner.invoke(app, ["support-bundle", "--confirm", "-o", str(out)], input=answer)
    assert result.exit_code == 1, result.output
    assert "Nothing was written." in result.output
    assert not out.exists()
