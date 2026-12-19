"""What runs inside an instrumented program warns and skips; it does not raise.

The database guard refuses a path inside a sealed capsule. Code that NovaFabric
runs on its own in the program (SDK capture, session write-through, permission
events), the local WAL and the lineage consumer turn that refusal into one
warning and no write.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.policy._engine import record_tool_permission_event
from novafabric.policy._models import (
    PolicyDecision,
    PolicyInput,
    PolicyResource,
    PolicySubject,
)
from novafabric.sdk import agent
from novafabric.session import new_session, rebuild_index, save_session
from novafabric.session.index import upsert_session

runner = CliRunner()


def _tree(root: Path) -> dict[str, bytes | None]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes() if p.is_file() else None
        for p in sorted(root.rglob("*"))
    }


def _seal(directory: Path) -> Path:
    (directory / ".seal").mkdir(parents=True)
    (directory / "capsule.yaml").write_text("run_id: x\n")
    return directory


@pytest.fixture
def sealed(tmp_path: Path) -> Path:
    return _seal(tmp_path / "sealed")


def _warnings(caplog: pytest.LogCaptureFixture, logger: str) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == logger and r.levelno == logging.WARNING
    ]


def test_an_agent_run_is_not_stopped_by_database_variables(
    sealed: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.delenv("NOVAFABRIC_SEAL_CONFIG", raising=False)
    monkeypatch.delenv("NOVAFABRIC_SEAL_DB_PATH", raising=False)
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["seal", "init", "--home", str(home)])
    assert result.exit_code == 0, result.output
    monkeypatch.setenv("NOVAFABRIC_DB_PATH", str(sealed / "registry.db"))
    monkeypatch.setenv("NOVAFABRIC_SEAL_DB_PATH", str(sealed / "seal.db"))
    before = _tree(sealed)

    @agent(name="a", version="1", capsule_dir=tmp_path / "runs")
    def work() -> int:
        return 42

    capsys.readouterr()
    assert work() == 42

    err = capsys.readouterr().err
    assert "NovaSeal sealing failed" in err
    assert "Lineage index update failed" in err
    assert _tree(sealed) == before
    (run,) = (tmp_path / "runs").iterdir()
    assert (run / "capsule.yaml").is_file()
    assert not (run / ".seal").exists()


def test_a_session_save_is_not_stopped_by_an_index_inside_a_capsule(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    root = tmp_path / "sessions"
    manifest = new_session(kind="conversation")
    save_session(manifest, root=root)
    rebuild_index(root=root)
    _seal(root)
    index = {p: p.read_bytes() for p in root.glob("*.db*")}

    with caplog.at_level(logging.WARNING):
        assert upsert_session(manifest.session_id, root=root) is False

    assert len(_warnings(caplog, "novafabric.session.index")) == 1
    assert {p: p.read_bytes() for p in root.glob("*.db*")} == index


def test_a_permission_event_for_a_database_inside_a_capsule_is_not_raised(
    sealed: Path,
) -> None:
    before = _tree(sealed)

    record_tool_permission_event(
        PolicyDecision(allow=True, reason="ok", policy_path="bundle/allow"),
        PolicyInput(
            action="read",
            subject=PolicySubject(user="u", roles=[]),
            resource=PolicyResource(kind="asset", ref="model@v1"),
            context={},
        ),
        capsule_id="cap",
        db_path=sealed / "events.db",
    )

    assert _tree(sealed) == before


def test_a_local_wal_inside_a_capsule_warns_once_and_stays_in_memory(
    sealed: Path, caplog: pytest.LogCaptureFixture
) -> None:
    from novafabric.object_capsule_store.local_wal import LocalWal

    before = _tree(sealed)

    with caplog.at_level(logging.WARNING):
        with LocalWal(sealed / "sub" / "wal.db") as wal:
            wal.enqueue("data/x", "0" * 64, "tenant", "run")
            wal.enqueue("data/y", "1" * 64, "tenant", "run")
            assert wal.pending_count() == 2

    (warning,) = _warnings(caplog, "novafabric.object_capsule_store.local_wal")
    assert "memory" in warning
    assert _tree(sealed) == before


@pytest.mark.parametrize("by_variable", [False, True], ids=["argument", "NOVA_KUZU_PATH"])
def test_a_lineage_consumer_for_a_capsule_warns_once_and_consumes_nothing(
    by_variable: bool,
    sealed: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from novafabric.lineage.consumer import LineageConsumer

    target = str(sealed / "sub" / "l.kuzu")
    if by_variable:
        monkeypatch.setenv("NOVA_KUZU_PATH", target)
    before = _tree(sealed)

    with caplog.at_level(logging.WARNING):
        consumer = LineageConsumer(kuzu_path=None if by_variable else target)
        # Returns before connecting: the messages stay on the stream.
        asyncio.run(consumer.run_from_nats())

    (warning,) = _warnings(caplog, "novafabric.lineage.consumer")
    assert "not consuming" in warning
    assert _tree(sealed) == before


def test_the_consume_command_fails_for_a_variable_inside_a_capsule(
    sealed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_KUZU_PATH", str(sealed / "l.kuzu"))
    before = _tree(sealed)

    result = runner.invoke(app, ["lineage", "consume"])

    assert result.exit_code == 1, result.output
    assert "Nothing was written" in " ".join(result.output.split())
    assert _tree(sealed) == before
