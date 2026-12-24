"""A server that cannot have its port says so first, not after "Listening"."""

from __future__ import annotations

import socket
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from typer.testing import CliRunner

from novafabric.cli._port import address_in_use
from novafabric.cli.main import app


@pytest.fixture()
def taken() -> Iterator[int]:
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        yield other.getsockname()[1]


@pytest.fixture()
def started(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """An isolated home; records whether a server was handed to uvicorn."""
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("NOVAFABRIC_SERVER_PORT", raising=False)
    calls: list[Any] = []
    monkeypatch.setattr(uvicorn, "run", lambda *args, **kwargs: calls.append(kwargs))
    return calls


@pytest.mark.parametrize(
    ("command", "way_out"),
    [
        (["serve", "--experimental", "--no-browser"], "nova serve --new-link --port {port}"),
        (["server", "start"], "choose another port with --port"),
    ],
)
def test_a_used_port_is_the_only_message(
    command: list[str], way_out: str, taken: int, started: list[Any], tmp_path: Path
) -> None:
    result = CliRunner().invoke(app, [*command, "--port", str(taken)])

    assert result.exit_code == 3, result.output
    assert f"port {taken} on 127.0.0.1 is already in use" in result.output
    assert way_out.format(port=taken) in result.output
    for claim in ("Listening", "Starting NovaFabric", "Press Ctrl+C", "oken"):
        assert claim not in result.output, claim
    assert started == []
    assert not list((tmp_path / "home").rglob("*token*"))


def test_a_free_port_is_not_reported(taken: int) -> None:
    assert address_in_use("127.0.0.1", taken)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        free = probe.getsockname()[1]
    assert not address_in_use("127.0.0.1", free)
    assert not address_in_use("no-such-host.invalid", free)
