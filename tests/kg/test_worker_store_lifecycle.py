"""One open store per process: why the worker exists, and that it keeps to it."""
from __future__ import annotations

import json
import signal
import subprocess
import sys
import threading
import types
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.kg import worker
from novafabric.kg.isolated import IsolatedKG

#: How often the store is used again, and how many agents each round adds.
_ROUNDS = 3
_AGENTS = 20

# ── the worker opens the store once and closes it in order ───────────────────


def _serve_with_a_recording_library(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, failing: bool
) -> list[str]:
    """Run one worker request with the real ``KGStore`` over a stand-in ``kuzu``."""
    events: list[str] = []

    class _Database:
        def __init__(self, path: str) -> None:
            events.append("open database")

        def close(self) -> None:
            events.append("close database")

    class _Connection:
        def __init__(self, database: _Database) -> None:
            events.append("open connection")

        def execute(self, *args: object, **kwargs: object) -> None:
            if "execute" not in events:
                events.append("execute")
            if failing:
                raise RuntimeError("query failed")

        def close(self) -> None:
            events.append("close connection")

    library = types.SimpleNamespace(Database=_Database, Connection=_Connection)
    monkeypatch.setitem(sys.modules, "kuzu", library)
    channel: Any = types.SimpleNamespace(
        send=lambda message: events.append(f"send {message['type']}")
    )
    request = {"path": str(tmp_path / "g.kuzu"), "op": "init", "args": {}}
    worker._serve(request, channel, threading.Event())
    return events


@pytest.mark.parametrize(("failing", "answer"), [(False, "result"), (True, "error")])
def test_the_store_is_opened_once_and_closed_before_the_answer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, failing: bool, answer: str
) -> None:
    events = _serve_with_a_recording_library(monkeypatch, tmp_path, failing=failing)

    assert events == [
        "open database",
        "open connection",
        "execute",
        "send closing",
        "close connection",
        "close database",
        f"send {answer}",
    ]


# ── the condition itself, with the real library ──────────────────────────────

#: What ``nova serve`` did before the worker: open the file again while the store
#: from the round before is still open, then write. ``KGStore`` refuses this now, so its
#: record of open stores is emptied each time. Run only in a child process.
_REOPEN_WHILE_OPEN = f"""
import ctypes, sys
ctypes.CDLL(None).prctl(4, 0, 0, 0, 0)  # PR_SET_DUMPABLE: leave no core or crash report
from novafabric.kg.store import KGStore, _open_stores

store = None
for round_ in range({_ROUNDS}):
    _open_stores.clear()
    store = KGStore(sys.argv[1])
    store.init_schema()
    print("opened", round_, flush=True)
    for i in range({_AGENTS}):
        agent = f"a{{round_}}-{{i}}"
        store.upsert_calls_edge(agent, f"m{{i}}", 1, 0, 0.9, agent)
        store.upsert_uses_tool_edge(agent, f"t{{round_}}-{{i}}", 1, 0, 0.9, agent)
print("survived", flush=True)
"""


@pytest.mark.skipif(sys.platform != "linux", reason="observed and pinned on Linux")
def test_reopening_an_open_store_kills_the_process(tmp_path: Path) -> None:
    """If this ever passes through, the library changed: revisit the worker's rule,
    and the refusal in ``KGStore`` that ``test_store_opened_once.py`` covers."""
    pytest.importorskip("kuzu")

    child = subprocess.run(
        [sys.executable, "-P", "-c", _REOPEN_WHILE_OPEN, str(tmp_path / "g.kuzu")],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    # It got as far as holding two stores on one file, and was then killed.
    assert "opened 1" in child.stdout, child.stderr
    assert "survived" not in child.stdout
    assert child.returncode < 0, (child.returncode, child.stderr)
    assert -child.returncode in {signal.SIGSEGV, signal.SIGABRT, signal.SIGBUS}


def _capsule(root: Path, round_: int) -> Path:
    capsule = root / f"run-{round_}"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text(yaml.safe_dump({"run_id": capsule.name}))
    calls = [
        {
            "model_call_id": f"c{round_}-{i}",
            "parent_span_id": f"a{round_}-{i}",
            "gen_ai.system": "openai",
            "gen_ai.request.model": f"m{i}",
            "started_at": "2026-01-01T00:00:00Z",
        }
        for i in range(_AGENTS)
    ]
    (capsule / "model-calls.jsonl").write_text("".join(json.dumps(c) + "\n" for c in calls))
    return capsule


def test_the_worker_reuses_a_filled_store_round_after_round(tmp_path: Path) -> None:
    pytest.importorskip("kuzu")
    store_path = tmp_path / "g.kuzu"
    kg = IsolatedKG()

    for round_ in range(_ROUNDS):
        reply = kg.call(store_path, "ingest", {"dirs": [str(_capsule(tmp_path, round_))]})
        (item,) = reply["items"]
        assert item["result"]["written"] > 0, item

    assert kg.disabled_reason is None
    # What the first and the last round wrote is still readable.
    for agent in ("a0-0", f"a{_ROUNDS - 1}-{_AGENTS - 1}"):
        assert kg.call(store_path, "agent_edges", {"agent_id": agent})["models"], agent


# ── temporary graph queries ──────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("op", "args", "expected"),
    [
        ("attack_path", {"source_id": "s", "target_id": "t"}, 1),
        ("attack_path", {"source_id": "t", "target_id": "s"}, None),
        ("blast_radius", {"node_id": "s", "upstream": False}, [("t", "tool", "b")]),
        ("blast_radius", {"node_id": "t", "upstream": True}, [("s", "run", "a")]),
    ],
)
def test_a_graph_query_answers_from_the_edges_it_was_sent(
    tmp_path: Path, op: str, args: dict[str, Any], expected: Any
) -> None:
    pytest.importorskip("kuzu")
    edge = {
        "edge_type": "executes",
        "source": {"node_id": "s", "kind": "run", "ref": "a"},
        "target": {"node_id": "t", "kind": "tool", "ref": "b"},
    }
    sent: list[dict[str, Any]] = []
    channel: Any = types.SimpleNamespace(send=sent.append)
    request = {
        "path": str(tmp_path / "g.kuzu"),
        "op": op,
        "args": {**args, "edges": [edge], "max_depth": 6},
    }
    worker._serve(request, channel, threading.Event())
    assert [message["type"] for message in sent] == ["closing", "result"]
    assert sent[-1]["value"] == expected
