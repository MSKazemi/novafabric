"""``nova lineage consume`` on a broker with no stream yet, in a new directory."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.lineage.consumer import LineageConsumer


class _Stop(Exception):
    pass


def test_the_stream_config_is_one_nats_py_can_send(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Through the real nats-py client: a mocked ``add_stream`` accepted any type."""
    nats = pytest.importorskip("nats")
    pytest.importorskip("kuzu")
    from nats.js.client import JetStreamContext

    sent: list[bytes] = []

    async def api_request(_self: object, subject: str, req: bytes = b"", **_k: object) -> None:
        if subject.endswith("STREAM.NAMES"):
            raise RuntimeError("no stream matches")
        sent.append(req)
        raise _Stop

    monkeypatch.setattr(JetStreamContext, "_api_request", api_request)
    connection = AsyncMock()
    connection.jetstream = lambda: JetStreamContext(connection)
    monkeypatch.setattr(nats, "connect", AsyncMock(return_value=connection))
    consumer = LineageConsumer(
        nats_url="nats://broker.example:4222",
        kuzu_path=str(tmp_path / "lineage.kuzu"),
        duplicate_window_s=300.0,
    )
    with pytest.raises(_Stop):
        asyncio.run(consumer.run_from_nats())
    assert b'"duplicate_window": 300000000000' in sent[0]


def test_the_directories_above_the_default_graph_are_created(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("NOVA_KUZU_PATH", raising=False)
    with patch.object(LineageConsumer, "run_from_nats", AsyncMock()):
        result = CliRunner().invoke(app, ["lineage", "consume"])
    assert result.exit_code == 0, result.output
    assert (tmp_path / ".nova" / "kg").is_dir()


def test_a_graph_directory_that_cannot_be_created_is_one_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "file").write_text("")
    run = AsyncMock()
    with patch.object(LineageConsumer, "run_from_nats", run):
        result = CliRunner().invoke(app, ["lineage", "consume", "--kuzu-path", "file/kg/x"])
    assert result.exit_code == 1, result.output
    assert "nova lineage consume failed" in result.output
    run.assert_not_called()
