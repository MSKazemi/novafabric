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
from novafabric.kg.close_crashes import record_close_crash

runner = CliRunner()


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / ".nf"))
    for name in ("NOVAFABRIC_BACKEND", "NOVAFABRIC_POSTGRES_DSN", "NOVAFABRIC_SEAL_CONFIG",
                 "NOVA_KG_PATH", "NOVAFABRIC_CAPSULE_DIR"):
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


@pytest.fixture
def graph_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    store = tmp_path / "private-name" / "g.kuzu"
    store.parent.mkdir()
    store.write_bytes(b"x")
    monkeypatch.setenv("NOVA_KG_PATH", str(store))
    return store


def test_doctor_says_that_a_worker_crashed_closing_the_graph_store(graph_store: Path) -> None:
    assert _troubleshoot.check_knowledge_graph().state is State.OK
    assert "Knowledge graph" not in runner.invoke(app, ["doctor"]).output

    for _ in range(2):
        record_close_crash(graph_store)

    for args in (["doctor"], ["doctor", "--troubleshoot"]):
        result = runner.invoke(app, args)
        assert result.exit_code == 0, result.output
        assert result.output.count("crashed 2 time(s) while closing the store") == 1
        assert "private-name" not in result.output


def test_a_damaged_crash_record_is_unknown_not_ok(graph_store: Path) -> None:
    graph_store.with_name("g.kuzu.close-crashes.json").write_text('{"count": "many"}')
    assert _troubleshoot.check_knowledge_graph().state is State.UNKNOWN


def test_no_graph_store_is_absent() -> None:
    assert _troubleshoot.check_knowledge_graph().state is State.ABSENT
