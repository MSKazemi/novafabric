"""Reading the knowledge graph does not write it.

Kuzu writes a store opened for writing again when it closes it (a checkpoint of
whatever its write-ahead log holds). A read must not depend on that succeeding,
so the read operations open the store read-only.

Every real store is opened in a child process: a native crash is a failed test,
not a dead test run.
"""
from __future__ import annotations

import json
import subprocess
import sys
import types
from pathlib import Path
from typing import Any

import pytest

from novafabric.kg.isolated import IsolatedKG
from novafabric.kg.store import KGStore

#: A writer that ends without closing, which leaves its writes in the log.
_WRITE_AND_DIE = """
import os, sys
from novafabric.kg.store import KGStore

store = KGStore(sys.argv[1])
store.init_schema()
for i in range(20):
    store.upsert_calls_edge("agent-a", f"model-{i}", 1, 0, 0.9, f"run-{i}")
os._exit(0)
"""

_CLI = "from novafabric.cli.main import app; app()"


def _files(folder: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()}


@pytest.fixture
def pending_store(tmp_path: Path) -> Path:
    """A store whose last writes are still in its write-ahead log."""
    pytest.importorskip("kuzu")
    folder = tmp_path / "kg"
    folder.mkdir()
    path = folder / "g.kuzu"
    subprocess.run(
        [sys.executable, "-P", "-c", _WRITE_AND_DIE, str(path)], check=True, timeout=120
    )
    assert (folder / "g.kuzu.wal").stat().st_size > 0
    return path


@pytest.mark.parametrize(
    ("op", "args"),
    [
        ("status", {}),
        ("audit", {}),
        ("topology", {"max_nodes": 100, "max_edges": 100}),
        ("agent_edges", {"agent_id": "agent-a"}),
    ],
)
def test_a_read_operation_sees_the_logged_writes_and_changes_no_file(
    pending_store: Path, op: str, args: dict[str, Any]
) -> None:
    before = _files(pending_store.parent)

    reply = IsolatedKG().call(pending_store, op, args)

    assert "model-19" in json.dumps(reply) or "20" in json.dumps(reply), reply
    assert _files(pending_store.parent) == before


@pytest.mark.parametrize(
    "command", [["status"], ["audit"], ["query", "agent-a", "--output", "json"]]
)
def test_a_read_command_changes_no_file(pending_store: Path, command: list[str]) -> None:
    before = _files(pending_store.parent)

    done = subprocess.run(
        [sys.executable, "-P", "-c", _CLI, "kg", *command, "--path", str(pending_store)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert done.returncode == 0, (done.returncode, done.stdout, done.stderr)
    assert _files(pending_store.parent) == before


def test_a_write_after_reads_still_reaches_the_store(pending_store: Path) -> None:
    kg = IsolatedKG()
    kg.call(pending_store, "status")

    kg.call(pending_store, "init")

    assert kg.call(pending_store, "status")["edge_count"] == 20
    assert kg.disabled_reason is None


def _library(refusal: str, opened: list[bool]) -> types.SimpleNamespace:
    """A stand-in ``kuzu`` that refuses every read-only open with *refusal*."""

    def _database(path: str, *, read_only: bool = False) -> object:
        opened.append(read_only)
        if read_only:
            raise RuntimeError(refusal)
        return object()

    return types.SimpleNamespace(Database=_database, Connection=lambda database: object())


def test_a_store_that_cannot_be_opened_read_only_is_opened_as_before(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    opened: list[bool] = []
    monkeypatch.setitem(sys.modules, "kuzu", _library("needs recovery", opened))
    (tmp_path / "g.kuzu").write_bytes(b"store")

    KGStore(tmp_path / "g.kuzu", read_only=True)

    assert opened == [True, False]


def test_a_locked_store_is_not_opened_for_writing_instead(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    opened: list[bool] = []
    monkeypatch.setitem(
        sys.modules, "kuzu", _library("IO exception: Could not set lock on file", opened)
    )
    (tmp_path / "g.kuzu").write_bytes(b"store")

    with pytest.raises(RuntimeError, match="Could not set lock"):
        KGStore(tmp_path / "g.kuzu", read_only=True)

    assert opened == [True]
