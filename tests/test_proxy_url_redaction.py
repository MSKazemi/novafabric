"""An upstream URL that does not parse as one is never echoed.

A password with ``#``, ``/`` or ``?`` in it, or a missing scheme, moves the
secret out of the place where userinfo is stripped. Every value is synthetic.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.proxy._url import redacted_url
from novafabric.proxy.api_proxy import ApiProxy
from novafabric.proxy.mcp_proxy import MCPHttpProxy


@pytest.mark.parametrize(
    "url",
    [
        "user:hunter2@host:80/x",
        "//user:hunter2@host/x",
        "http://user:hunter2#ss@host",
        "http://user:4242#ss@host",
        "http://user:4242/ss@host",
        "http://user:4242?ss@host",
        "http://user:hunter2[@host",
        "http://user%3Ahunter2%40host/x",
        "ftp://user:hunter2@host",
        "http://",
    ],
)
def test_an_invalid_url_is_not_shown(url: str) -> None:
    assert redacted_url(url) == "<invalid URL, not shown>"


def test_a_valid_url_keeps_its_host_port_and_path() -> None:
    assert (
        redacted_url("https://u:p@api.example.com:8443/v1?key=s#f")
        == "https://api.example.com:8443/v1"
    )
    assert redacted_url("http://[::1]:8080/v1") == "http://[::1]:8080/v1"


@pytest.mark.parametrize("proxy", [ApiProxy, MCPHttpProxy])
def test_a_refused_upstream_url_is_not_echoed(proxy: type) -> None:
    with pytest.raises(ValueError, match="must start with http") as err:
        proxy(
            listen_host="127.0.0.1",
            listen_port=0,
            upstream_url="user:hunter2@host:80/x",
            writer=None,
            parent_span_id="0" * 16,
        )
    assert "hunter2" not in str(err.value)


@pytest.mark.parametrize("command", ["mcp-proxy", "api-proxy"])
def test_the_command_does_not_echo_a_refused_url(
    command: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(
        app,
        [command, "--listen", "127.0.0.1:18765", "--upstream-url", "user:hunter2@host:80/x",
         "--capsule-dir", str(tmp_path / "capsule")],
    )
    assert result.exit_code != 0
    assert "hunter2" not in result.output
    assert "hunter2" not in str(result.exception)


@pytest.mark.parametrize("proxy", [ApiProxy, MCPHttpProxy])
@pytest.mark.parametrize(
    "url", ["http://user:hunter2#ss@host", "https://user:hunter2/ss@host", "http://u:4242#ss@host"]
)
def test_a_url_with_an_unencoded_password_is_refused(proxy: type, url: str) -> None:
    """Accepted, the HTTP client's own error quotes a piece of it on every call."""
    with pytest.raises(ValueError, match="URL not shown") as err:
        proxy(
            listen_host="127.0.0.1",
            listen_port=0,
            upstream_url=url,
            writer=None,
            parent_span_id="0" * 16,
        )
    assert "hunter2" not in str(err.value) and "4242" not in str(err.value)
    assert err.value.__context__ is None or err.value.__suppress_context__
