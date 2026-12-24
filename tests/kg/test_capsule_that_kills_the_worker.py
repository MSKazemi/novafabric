"""One capsule that ends the graph worker is left out; the graph goes on for the others.

The stand-in workers die by a signal. The real ones get a memory limit so low that
any capsule with a few edges passes it.
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

import pytest

from novafabric.kg.ingest_tracker import IngestTracker, note_ingested, read_left_out
from novafabric.kg.isolated import (
    CRASH_LOOP_LIMIT,
    IsolatedKG,
    KGBusyError,
    KGCapsuleError,
    KGUnavailableError,
)

DIE = "os.kill(os.getpid(), signal.SIGSEGV)\n"


def _say(message: dict[str, Any]) -> str:
    return f"print({json.dumps(message)!r}, flush=True)\n"


def _progress(name: str) -> str:
    return _say({"type": "progress", "item": name, "dir": f"/runs/{name}"})


def _item(name: str) -> dict[str, Any]:
    return {"dir": f"/runs/{name}", "result": {"written": 1}}


def _kg(tmp_path: Path, bodies: dict[str, str], **kwargs: Any) -> tuple[IsolatedKG, Path]:
    """A gateway whose worker runs ``bodies[op]``; the file names each op it was asked for."""
    asked = tmp_path / "asked"
    script = tmp_path / "stand_in.py"
    script.write_text(
        "import json, os, signal, sys, time\n"
        "op = json.loads(sys.stdin.readline())['op']\n"
        f"open({str(asked)!r}, 'a').write(op + ' ')\n"
        f"exec({bodies!r}[op])\n",
        encoding="utf-8",
    )
    return IsolatedKG(command=(sys.executable, "-I", str(script)), **kwargs), asked


WRITABLE = _say({"type": "result", "value": None})


def test_the_capsule_is_left_out_and_the_finished_ones_are_kept(tmp_path: Path) -> None:
    body = _progress("one") + _say({"type": "item", "item": _item("one")}) + _progress("two") + DIE
    kg, asked = _kg(tmp_path, {"ingest": body, "check_writable": WRITABLE})

    reply = kg.call(tmp_path / "g.kuzu", "ingest", {"dirs": ["/runs/one", "/runs/two", "/runs/3"]})

    assert reply["stopped"] is False
    assert reply["items"][0] == _item("one")
    (left,) = reply["items"][1:]
    assert left["dir"] == "/runs/two" and left["left_out"] is True
    assert "SIGSEGV" in left["error"] and "two" not in left["error"]
    assert kg.disabled_reason is None
    assert asked.read_text().split() == ["ingest", "check_writable"]


def test_such_capsules_never_add_up_to_the_five(tmp_path: Path) -> None:
    kg, _ = _kg(tmp_path, {"ingest": _progress("bad") + DIE, "check_writable": WRITABLE})
    for _ in range(CRASH_LOOP_LIMIT + 1):
        reply = kg.call(tmp_path / "g.kuzu", "ingest", {"dirs": ["/runs/bad"]})
        assert reply["items"][0]["left_out"] is True
        assert kg.disabled_reason is None


def test_a_store_that_cannot_be_written_is_a_failure_and_blames_no_capsule(
    tmp_path: Path,
) -> None:
    kg, _ = _kg(
        tmp_path, {"ingest": _progress("bad") + DIE, "check_writable": DIE},
        close_crash_retry_s=0.0,
    )
    for failure in range(1, CRASH_LOOP_LIMIT + 1):
        with pytest.raises(KGUnavailableError, match="could not write") as raised:
            kg.call(tmp_path / "g.kuzu", "ingest", {"dirs": ["/runs/bad"]})
        assert ("until the server restarts" in str(raised.value)) is (failure == CRASH_LOOP_LIMIT)
    with pytest.raises(KGUnavailableError):
        kg.call(tmp_path / "g.kuzu", "status")


def test_a_store_locked_after_the_death_is_busy_and_blames_no_capsule(tmp_path: Path) -> None:
    locked = _say({"type": "error", "kind": "busy", "message": "x"})
    kg, _ = _kg(tmp_path, {"ingest": _progress("bad") + DIE, "check_writable": locked})
    with pytest.raises(KGBusyError):
        kg.call(tmp_path / "g.kuzu", "ingest", {"dirs": ["/runs/bad"]})
    assert kg.disabled_reason is None


def test_a_death_outside_a_capsule_still_counts(tmp_path: Path) -> None:
    after = _progress("one") + _say({"type": "item", "item": _item("one")})
    for body in (DIE, after + _say({"type": "closing"}) + DIE):
        kg, asked = _kg(tmp_path, {"ingest": body, "check_writable": WRITABLE})
        with pytest.raises(KGUnavailableError):
            kg.call(tmp_path / "g.kuzu", "ingest", {"dirs": ["/runs/one"]})
        assert "check_writable" not in asked.read_text()
        assert kg.disabled_reason is not None
        asked.unlink()


def test_a_silent_worker_and_one_capsule_alone(tmp_path: Path) -> None:
    kg, _ = _kg(
        tmp_path,
        {"ingest_capsule": _progress("slow") + "time.sleep(60)\n", "check_writable": WRITABLE},
        idle_timeout=1.0,
    )
    with pytest.raises(KGCapsuleError, match="did not respond") as raised:
        kg.call(tmp_path / "g.kuzu", "ingest_capsule", {"dir": "/runs/slow"})
    assert raised.value.capsule == "/runs/slow"
    assert kg.disabled_reason is None


# ── the record ───────────────────────────────────────────────────────────────


def test_the_record_outlives_the_server_and_an_ingest_ends_it(tmp_path: Path) -> None:
    store = tmp_path / "g.kuzu"
    path = tmp_path / "ingest_tracker.db"
    assert read_left_out(store) == [] and not path.exists()  # a look creates nothing
    first = IngestTracker(path)
    first.leave_out("/runs/bad", "too much memory")
    first.close()

    again = IngestTracker(path)
    assert again.is_left_out("/runs/bad") and not again.contains("/runs/bad")
    (row,) = read_left_out(store)
    assert (row.capsule_path, row.reason) == ("/runs/bad", "too much memory") and row.since
    again.mark("/runs/bad")
    assert again.contains("/runs/bad") and not again.is_left_out("/runs/bad")
    assert read_left_out(store) == []

    again.leave_out("/runs/bad", "x")
    note_ingested(store, "/runs/other")  # was never left out: no record is made
    note_ingested(store, "/runs/bad")
    assert again.all_paths() == ["/runs/bad"] and again.left_out() == []
    again.close()


def test_a_tracker_of_an_earlier_release_has_nothing_left_out(tmp_path: Path) -> None:
    conn = sqlite3.connect(tmp_path / "ingest_tracker.db")
    conn.execute("CREATE TABLE ingest_state (capsule_path TEXT PRIMARY KEY, ingested_at TEXT)")
    conn.commit()
    conn.close()
    assert read_left_out(tmp_path / "g.kuzu") == []


def test_a_new_store_and_a_purge_forget_the_record(tmp_path: Path) -> None:
    pytest.importorskip("kuzu")
    from novafabric.kg.store import KGStore
    from novafabric.retention import derived

    tracker = IngestTracker(tmp_path / "ingest_tracker.db")
    tracker.leave_out("/runs/bad", "x")
    KGStore(tmp_path / "g.kuzu").close()
    assert tracker.left_out() == []

    capsule = tmp_path / "runs" / "bad"
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text("run_id: bad\n", encoding="utf-8")
    entry = derived.graph_entry(capsule)
    tracker.leave_out(entry.resolved, "x")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("NOVA_KG_PATH", str(tmp_path / "g.kuzu"))
        derived.set_ingest_tracked([entry], False)
    assert tracker.left_out() == []
    tracker.close()


# ── the real worker ──────────────────────────────────────────────────────────

#: The real worker with four engine threads. Kuzu starts one for each core, and each takes
#: memory, so with many cores a small capsule would pass the limit of the test below too.
ENGINE_THREADS = 4
FOUR_THREAD_WORKER = (
    sys.executable, "-P", "-X", "faulthandler", "-c",
    "import functools, kuzu\n"
    f"kuzu.Database = functools.partial(kuzu.Database, max_num_threads={ENGINE_THREADS})\n"
    "from novafabric.kg.worker import main\n"
    "main()\n",
)


def _capsule(root: Path, name: str, tools: int) -> Path:
    capsule = root / name
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(f"run_id: {name}\n", encoding="utf-8")
    calls = (
        {"tool_call_id": f"c{n}", "tool_name": f"srv{n}:{name}-{n}", "agent_id": name}
        for n in range(tools)
    )
    (capsule / "tool-calls.jsonl").write_text(
        "".join(json.dumps(call) + "\n" for call in calls), encoding="utf-8"
    )
    return capsule


def _nodes(store: Path) -> dict[str, int]:
    counts: dict[str, int] = IsolatedKG().call(store, "status")["node_counts"]
    return counts


@pytest.mark.skipif(not Path("/proc/self/statm").exists(), reason="memory is read from /proc")
def test_a_real_capsule_over_the_limit_leaves_no_trace_and_the_next_one_goes_in(
    tmp_path: Path,
) -> None:
    pytest.importorskip("kuzu")
    store = tmp_path / "g.kuzu"
    IsolatedKG().call(store, "init")
    small, big = _capsule(tmp_path / "runs", "small", 2), _capsule(tmp_path / "runs", "big", 700)
    # What an empty worker needs, and room for some of the capsule's edges: not for all.
    kg = IsolatedKG(command=FOUR_THREAD_WORKER, max_memory_mb=260)

    reply = kg.call(store, "ingest", {"dirs": [str(big), str(small)]})
    assert len(reply["items"]) == 1, reply
    left = reply["items"][0]
    assert left.get("left_out") is True and "260 MiB of memory" in left["error"], reply
    assert _nodes(store)["Tool"] == 0  # all of a capsule, or none of it

    restarted = IsolatedKG(command=FOUR_THREAD_WORKER, max_memory_mb=260)
    reply = restarted.call(store, "ingest", {"dirs": [str(small)]})
    # .get: a capsule that was left out has no result, and the reply says why.
    assert reply["items"][0].get("result", {}).get("written") == 4, reply
    assert _nodes(store)["Tool"] == 2


def test_a_check_leaves_nothing_in_the_store(tmp_path: Path) -> None:
    pytest.importorskip("kuzu")
    store = tmp_path / "g.kuzu"
    IsolatedKG().call(store, "init")
    IsolatedKG().call(store, "check_writable")
    status = IsolatedKG().call(store, "status")
    assert status["edge_count"] == 0 and set(status["node_counts"].values()) == {0}


def test_a_refused_edge_costs_only_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The writes of a capsule share a transaction: one that fails must not lose the rest."""
    pytest.importorskip("kuzu")
    from novafabric.kg.capsule_ingest import ingest_capsule_dir
    from novafabric.kg.pipeline import KGIngestionPipeline
    from novafabric.kg.store import KGStore

    store = KGStore(tmp_path / "g.kuzu")
    store.init_schema()
    real = store.upsert_uses_tool_edge

    def _refuse(**kwargs: Any) -> None:
        real(**kwargs)
        if kwargs["tool_id"].endswith("mixed-1"):
            raise RuntimeError("refused")

    monkeypatch.setattr(store, "upsert_uses_tool_edge", _refuse)
    pipeline = KGIngestionPipeline(store)
    result = ingest_capsule_dir(pipeline, _capsule(tmp_path / "runs", "mixed", 3))
    assert result.written == 5  # three SERVED_BY and the two USES_TOOL that were not refused
    assert pipeline.pending_count == 1
    monkeypatch.undo()
    pipeline.flush_to_store()
    tools = store.query_agent_tools("mixed")
    store.close()
    assert sorted(row["call_count"] for row in tools) == [1, 1, 1]
