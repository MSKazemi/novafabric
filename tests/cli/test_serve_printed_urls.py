"""The URLs `nova serve` prints (and opens) are the ones it serves (review cli-b-19).

With ``--tls-cert/--tls-key`` the dashboard and API URLs — carrying the admin
token — were printed and opened as ``http://`` against an HTTPS listener; a
``--host ::1`` URL was printed unbracketed (``http://::1:4321``); and unusable TLS
material was detected only after the token was minted and the panel printed.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import socket
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from rich.console import Console
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.serve import token_store
from novafabric.serve.browser_session import BrowserSessions

runner = CliRunner()


class _FakeApp:
    def __init__(self) -> None:
        self.state = type("State", (), {})()

    def include_router(self, router: object) -> None:
        pass

    def mount(self, *args: Any, **kwargs: Any) -> None:
        pass


@pytest.fixture
def served(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    calls: dict[str, Any] = {"tokens": 0}

    def _token() -> str:
        calls["tokens"] += 1
        return "tok-abc"

    monkeypatch.setattr("novafabric.serve.auth.generate_token", _token)
    monkeypatch.setattr("novafabric.serve.auth.write_token_file", lambda t: tmp_path / ".tok")
    monkeypatch.setattr("novafabric.serve.app.create_app", lambda **kw: _FakeApp())
    import uvicorn

    def _fake_run(app_obj: object, **kwargs: Any) -> None:
        calls["run"] = kwargs

    monkeypatch.setattr(uvicorn, "run", _fake_run)
    monkeypatch.delenv("NOVA_TLS_CERT_PATH", raising=False)
    monkeypatch.delenv("NOVA_TLS_KEY_PATH", raising=False)
    return calls


def _self_signed(tmp_path: Path) -> tuple[Path, Path]:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name)
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=30))
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = tmp_path / "cert.pem", tmp_path / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ))
    key_path.chmod(0o600)
    return cert_path, key_path


class _InlineThread:
    """Runs the browser-opening thread at once, so the test sees its URL."""

    def __init__(self, target: Any, **kwargs: Any) -> None:
        self._target = target

    def start(self) -> None:
        self._target()


def _serve(tmp_path: Path, *extra: str) -> Any:
    return runner.invoke(
        app,
        ["serve", "--experimental", "--no-browser", "--capsule-dir", str(tmp_path / "caps"),
         *extra],
    )


def test_with_tls_every_printed_url_is_https(tmp_path: Path, served: dict[str, Any]) -> None:
    cert, key = _self_signed(tmp_path)
    result = _serve(tmp_path, "--tls-cert", str(cert), "--tls-key", str(key))
    assert result.exit_code == 0, result.output
    assert "https://127.0.0.1:" in result.output
    assert "http://127.0.0.1" not in result.output


def test_without_tls_the_urls_are_http(tmp_path: Path, served: dict[str, Any]) -> None:
    result = _serve(tmp_path)
    assert result.exit_code == 0, result.output
    assert "http://127.0.0.1:" in result.output


def test_an_ipv6_host_is_bracketed(tmp_path: Path, served: dict[str, Any]) -> None:
    result = _serve(tmp_path, "--host", "::1")
    assert result.exit_code == 0, result.output
    assert "http://[::1]:" in result.output
    assert "http://::1:" not in result.output


def test_unusable_tls_material_fails_before_a_token_is_minted(
    tmp_path: Path, served: dict[str, Any]
) -> None:
    result = _serve(tmp_path, "--tls-cert", str(tmp_path / "missing.pem"),
                    "--tls-key", str(tmp_path / "missing.key"))
    assert result.exit_code == 2, result.output
    assert served["tokens"] == 0
    assert "Dashboard:" not in result.output


def test_the_api_docs_link_never_carries_the_token(
    tmp_path: Path, served: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    # /api/docs and /api/openapi.json are public pages (Scope.public) that read
    # no token from their URL, so a token there could only end up in shell
    # scrollback and browser history.
    monkeypatch.setattr("novafabric.cli.serve._stdout_is_terminal", lambda: True)
    monkeypatch.setenv("COLUMNS", "200")
    result = _serve(tmp_path)
    assert result.exit_code == 0, result.output
    docs_lines = [ln for ln in result.output.splitlines() if "API docs:" in ln]
    assert len(docs_lines) == 1, result.output
    assert "/api/docs" in docs_lines[0]
    assert "tok-abc" not in docs_lines[0]
    assert "token=" not in docs_lines[0]
    assert "/dashboard?ticket=" in result.output


def test_a_printed_link_carries_a_single_use_ticket_not_the_token(
    tmp_path: Path, served: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[str] = []
    monkeypatch.setattr("novafabric.cli.serve._stdout_is_terminal", lambda: True)
    monkeypatch.setattr("webbrowser.open", lambda url: opened.append(url))
    monkeypatch.setattr("threading.Thread", _InlineThread)
    monkeypatch.setattr("time.sleep", lambda s: None)
    monkeypatch.setenv("COLUMNS", "200")
    result = runner.invoke(
        app,
        ["serve", "--experimental", "--topology", "--capsule-dir", str(tmp_path / "caps")],
    )
    assert result.exit_code == 0, result.output
    assert "tok-abc" not in result.output
    printed = re.findall(r"\?ticket=([A-Za-z0-9_-]+)", result.output)
    assert len(printed) == 2, result.output  # dashboard and topology
    assert len(opened) == 1 and "tok-abc" not in opened[0]
    # Every link has its own ticket: using the opened one leaves the printed ones.
    assert len({*printed, opened[0].split("?ticket=")[1]}) == 3


def test_a_start_that_is_not_interactive_prints_no_ticket_and_no_token(
    tmp_path: Path, served: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("novafabric.cli.serve._stdout_is_terminal", lambda: False)
    monkeypatch.setenv("COLUMNS", "200")
    result = _serve(tmp_path)
    assert result.exit_code == 0, result.output
    assert "ticket=" not in result.output
    assert "token=" not in result.output
    assert "tok-abc" not in result.output


@pytest.fixture
def running(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[int]:
    """A NOVAFABRIC_HOME a server has used, and a port something listens on."""
    home = tmp_path / "home"
    home.mkdir()
    (home / ".serve-token").write_text("tok-abc")
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("COLUMNS", "60")
    monkeypatch.delenv("NOVA_TLS_CERT_PATH", raising=False)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        yield listener.getsockname()[1]


def test_new_link_prints_a_ticket_the_running_server_accepts(
    tmp_path: Path, running: int
) -> None:
    result = runner.invoke(app, ["serve", "--new-link", "--port", str(running)])
    assert result.exit_code == 0, result.output
    (ticket,) = re.findall(
        rf"^Dashboard: http://127\.0\.0\.1:{running}/dashboard\?ticket=([\w-]+)$",
        result.output,
        re.MULTILINE,
    )
    assert "tok-abc" not in result.output
    assert "Topology:" not in result.output
    server = BrowserSessions("tok-abc", link_dir=tmp_path / "home" / "serve-links")
    assert server.redeem_link_ticket(ticket) == "tok-abc"


def test_new_link_with_topology_prints_one_ticket_per_page(running: int) -> None:
    result = runner.invoke(app, ["serve", "--new-link", "--topology", "--port", str(running)])
    assert result.exit_code == 0, result.output
    tickets = re.findall(r"\?ticket=([\w-]+)", result.output)
    assert len(set(tickets)) == 2, result.output
    assert "/topology/?ticket=" in result.output


def test_new_link_without_a_server_fails_and_leaves_nothing(tmp_path: Path, running: int) -> None:
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        port = unused.getsockname()[1]
    result = runner.invoke(app, ["serve", "--new-link", "--port", str(port)])
    assert result.exit_code == 1, result.output
    assert "ticket=" not in result.output
    assert not (tmp_path / "home" / "serve-links").exists()


def test_new_link_in_a_home_no_server_has_used_fails(
    tmp_path: Path, running: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "other"))
    result = runner.invoke(app, ["serve", "--new-link", "--port", str(running)])
    assert result.exit_code == 1, result.output
    assert "NOVAFABRIC_HOME" in result.output
    assert "ticket=" not in result.output


@pytest.mark.parametrize("scope", ["read", "operate"])
def test_new_link_with_a_scope_prints_a_link_of_that_scope(
    tmp_path: Path, running: int, scope: str
) -> None:
    result = runner.invoke(
        app, ["serve", "--new-link", "--scope", scope, "--port", str(running)]
    )
    assert result.exit_code == 0, result.output
    (ticket,) = re.findall(r"\?ticket=([\w-]+)", result.output)
    assert f"{scope} scope" in result.output
    assert "tok-abc" not in result.output
    (record,) = token_store.load()
    assert record["scope"] == scope
    assert record["fingerprint"] in result.output
    server = BrowserSessions("tok-abc", link_dir=tmp_path / "home" / "serve-links")
    token = server.redeem_link_ticket(ticket)
    assert token != "tok-abc" and token not in result.output
    assert token_store.find_active(token) is not None


@pytest.mark.parametrize(
    "args",
    [
        ["--new-link", "--scope", "admin"],
        ["--new-link", "--scope", "audit"],
        ["--experimental", "--scope", "read"],
        ["--new-link", "--end-sessions"],
    ],
)
def test_options_that_do_not_go_together_are_refused(running: int, args: list[str]) -> None:
    result = runner.invoke(app, ["serve", *args, "--port", str(running)])
    assert result.exit_code == 2, result.output
    assert "ticket=" not in result.output
    assert token_store.load() == []


def test_end_sessions_ends_them_without_a_restart(tmp_path: Path, running: int) -> None:
    server = BrowserSessions("tok-abc", link_dir=tmp_path / "home" / "serve-links")
    session_id, page_key = server.open("tok-abc")
    result = runner.invoke(app, ["serve", "--end-sessions"])
    assert result.exit_code == 0, result.output
    assert "tok-abc" not in result.output
    assert server.token_for(session_id, page_key) is None


def test_end_sessions_revokes_the_tokens_of_scoped_links_only(
    tmp_path: Path, running: int
) -> None:
    linked = runner.invoke(app, ["serve", "--new-link", "--scope", "read", "--port", str(running)])
    assert linked.exit_code == 0, linked.output
    token_store.issue("ci", "ci-token", "read")

    result = runner.invoke(app, ["serve", "--end-sessions"])

    assert result.exit_code == 0, result.output
    assert "revoked 1 dashboard-link and topology-viewer token" in " ".join(result.output.split())
    states = {r["label"]: bool(r.get("revoked")) for r in token_store.load()}
    assert states == {"dashboard-link": True, "ci": False}


def test_new_link_with_admin_rights_is_recorded_without_its_ticket(
    tmp_path: Path, running: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "audit.jsonl"
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(log))

    result = runner.invoke(app, ["serve", "--new-link", "--port", str(running)])

    assert result.exit_code == 0, result.output
    (record,) = [json.loads(line) for line in log.read_text().splitlines()]
    assert record["action"] == "session.new_link"
    ticket = result.output.split("?ticket=")[1].split()[0]
    assert ticket not in log.read_text()
    assert "tok-abc" not in log.read_text()


def test_new_link_is_still_printed_when_the_record_cannot_be_written(
    running: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(**_: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("novafabric.serve.audit.append", refuse)

    result = runner.invoke(app, ["serve", "--new-link", "--port", str(running)])

    assert result.exit_code == 0, result.output
    assert "?ticket=" in result.output
    assert "audit record of this link was not written" in " ".join(result.output.split())


def test_end_sessions_is_recorded_without_any_token(
    tmp_path: Path, running: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "audit.jsonl"
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(log))

    result = runner.invoke(app, ["serve", "--end-sessions"])

    assert result.exit_code == 0, result.output
    (record,) = [json.loads(line) for line in log.read_text().splitlines()]
    assert record["action"] == "session.end_all"
    assert record["args"] == {"revoked_tokens": 0}
    assert "tok-abc" not in log.read_text()


def test_end_sessions_still_succeeds_when_the_record_cannot_be_written(
    tmp_path: Path, running: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(**_: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("novafabric.serve.audit.append", refuse)

    result = runner.invoke(app, ["serve", "--end-sessions"])

    assert result.exit_code == 0, result.output
    assert "audit record of this was not written" in " ".join(result.output.split())


def test_end_sessions_in_a_home_no_server_has_used_fails(
    tmp_path: Path, running: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "other"))
    result = runner.invoke(app, ["serve", "--end-sessions"])
    assert result.exit_code == 1, result.output
    assert "NOVAFABRIC_HOME" in result.output


@pytest.mark.parametrize("width", [60, 80, 200])
def test_the_start_panel_says_how_to_get_another_link(
    tmp_path: Path, served: dict[str, Any], monkeypatch: pytest.MonkeyPatch, width: int
) -> None:
    """The command sits on a line of its own, whole, at any terminal width.

    ``serve.console`` fixes its width when the module is imported, so the width is set on
    the console itself: setting ``COLUMNS`` here would depend on which test imported
    ``serve`` first. A command split across two lines cannot be selected and pasted.
    """
    monkeypatch.setattr("novafabric.cli.serve._stdout_is_terminal", lambda: True)
    monkeypatch.setattr("novafabric.cli.serve.console", Console(width=width))
    result = _serve(tmp_path)
    command_lines = [
        line for line in result.output.splitlines() if "nova serve --new-link" in line
    ]
    assert any(
        re.fullmatch(r"│\s+nova serve --new-link\s+│", line) for line in command_lines
    ), result.output


@pytest.mark.parametrize(
    ("value", "trusted"), [(None, ""), ("", ""), ("127.0.0.1", "127.0.0.1")]
)
def test_proxy_headers_are_trusted_only_when_asked(
    tmp_path: Path,
    served: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    value: str | None,
    trusted: str,
) -> None:
    """uvicorn's default trusts 127.0.0.1: any local process could claim https."""
    if value is None:
        monkeypatch.delenv("FORWARDED_ALLOW_IPS", raising=False)
    else:
        monkeypatch.setenv("FORWARDED_ALLOW_IPS", value)
    result = _serve(tmp_path)
    assert result.exit_code == 0, result.output
    assert served["run"]["forwarded_allow_ips"] == trusted
    assert served["run"]["proxy_headers"] is bool(trusted)


def test_new_link_command_names_a_non_default_port(
    tmp_path: Path, served: dict[str, Any]
) -> None:
    """``--new-link`` looks at 4321, so the printed command found no server on another port."""
    result = _serve(tmp_path, "--port", "4399")
    text = " ".join(result.output.replace("│", " ").split())
    assert "nova serve --new-link --port 4399" in text
    assert "--new-link --port" not in _serve(tmp_path).output


def test_a_port_in_use_says_what_to_do(
    tmp_path: Path, served: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    import socket

    import uvicorn

    def _cannot_start(app_obj: object, **kwargs: Any) -> None:
        raise SystemExit(3)  # what uvicorn does after a bind error

    monkeypatch.setattr(uvicorn, "run", _cannot_start)
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        port = other.getsockname()[1]
        result = _serve(tmp_path, "--port", str(port))
    assert result.exit_code == 3
    assert f"port {port} on 127.0.0.1 is already in use" in result.output
    assert f"nova serve --new-link --port {port}" in result.output
    # Another startup failure is not blamed on the port.
    result = _serve(tmp_path, "--port", str(port))
    assert result.exit_code == 3
    assert "already in use" not in result.output


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1"])
def test_the_banner_says_localhost_when_it_is(
    tmp_path: Path, served: dict[str, Any], host: str
) -> None:
    result = _serve(tmp_path, "--host", host)
    assert result.exit_code == 0, result.output
    assert "answers this machine only" in result.output


def test_the_banner_does_not_say_localhost_only_on_every_address(
    tmp_path: Path, served: dict[str, Any]
) -> None:
    """In a container it listened on 0.0.0.0 and printed "binds to 127.0.0.1 only"."""
    result = _serve(tmp_path, "--host", "0.0.0.0", "--insecure")
    assert result.exit_code == 0, result.output
    assert "listens on 0.0.0.0, not only on localhost" in result.output
    assert "only (localhost)" not in result.output
