"""``nova kg ingest --source nats`` and ``nova collector rebuild`` with a URL that cannot work.

As for ``nova lineage consume``: a host name that does not exist ends the first connection at
its first attempt, a server that may still be starting is tried as often as before. Through the
real nats-py client; only the socket layer below it is replaced.
"""

from __future__ import annotations

import asyncio
import socket
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

pytest.importorskip("nats")
pytest.importorskip("kuzu")

URL = "nats://user:" + "hidden" + "-word@nowhere.invalid:4222"
KG_INGEST = ["kg", "ingest", "--source", "nats", "--path", "kg.kuzu", "--nats-url"]
REBUILD = ["collector", "rebuild", "--target", "out", "--nats-url"]
NO_SUCH_NAME = socket.gaierror(socket.EAI_NONAME, "Name or service not known")


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home" / "nf"))
    for name in ("NOVA_NATS_URL", "NOVA_NATS_STREAM", "NOVA_NATS_SUBJECT"):
        monkeypatch.delenv(name, raising=False)


def _attempts(monkeypatch: pytest.MonkeyPatch, command: list[str], error: Exception) -> tuple[int, str]:
    """Run *command* on a network that answers with *error*; no pause is waited for."""
    attempts = 0
    real_sleep = asyncio.sleep

    async def open_connection(*_: object, **__: object) -> None:
        nonlocal attempts
        attempts += 1
        raise error

    async def sleep(_delay: float, *_: object) -> None:
        await real_sleep(0)

    monkeypatch.setattr(asyncio, "open_connection", open_connection)
    monkeypatch.setattr(asyncio, "sleep", sleep)
    result = CliRunner().invoke(app, [*command, URL])
    assert isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == 1, result.output
    assert "Traceback" not in result.output and "hidden" not in result.output
    return attempts, " ".join(result.output.split())


@pytest.mark.parametrize("command", [KG_INGEST, REBUILD], ids=["kg ingest", "collector rebuild"])
@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (NO_SUCH_NAME, "its host name does not exist"),
        (UnicodeError("label too long"), "it does not hold a usable host name"),
    ],
    ids=["no such name", "not a host name"],
)
def test_a_url_that_cannot_work_is_refused_at_the_first_attempt(
    command: list[str], error: Exception, reason: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempts, output = _attempts(monkeypatch, command, error)
    assert attempts == 1
    assert f"cannot use the NATS URL: {reason}. Check --nats-url" in output


@pytest.mark.parametrize(
    ("command", "expected"), [(KG_INGEST, 61), (REBUILD, 2)], ids=["kg ingest", "collector rebuild"]
)
def test_a_server_that_refuses_is_tried_as_often_as_before(
    command: list[str], expected: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempts, output = _attempts(monkeypatch, command, ConnectionRefusedError(111, "refused"))
    assert attempts == expected
    assert "NoServersError" in output
