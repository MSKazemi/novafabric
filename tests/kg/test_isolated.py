"""The KG worker process: one store per child, closed in order, failures contained."""
from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from novafabric.kg.isolated import (
    IsolatedKG,
    KGBusyError,
    KGOpError,
    KGUnavailableError,
)


def _fake(tmp_path: Path, body: str, **kwargs: Any) -> tuple[IsolatedKG, Path]:
    spawned = tmp_path / "spawned"
    script = tmp_path / "fake_worker.py"
    script.write_text(
        "import json, os, signal, sys, time\n"
        f"open({str(spawned)!r}, 'a').write('x')\n"
        "sys.stdin.readline()\n" + body,
        encoding="utf-8",
    )
    return IsolatedKG(command=(sys.executable, "-I", str(script)), **kwargs), spawned


def _reply(message: dict[str, Any]) -> str:
    return f"print({json.dumps(message)!r}, flush=True)\n"


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("os.kill(os.getpid(), signal.SIGSEGV)\n", "SIGSEGV"),
        ("os.kill(os.getpid(), signal.SIGKILL)\n", "SIGKILL"),
        ("sys.exit(3)\n", "status 3"),
        ("", "status 0"),  # exits cleanly without an answer
    ],
)
def test_a_child_that_dies_disables_and_is_not_restarted(
    tmp_path: Path, body: str, expected: str
) -> None:
    kg, spawned = _fake(tmp_path, body)
    with pytest.raises(KGUnavailableError, match=expected):
        kg.call(tmp_path / "g.kuzu", "status")
    with pytest.raises(KGUnavailableError, match=expected):
        kg.call(tmp_path / "g.kuzu", "status")
    assert spawned.read_text() == "x"


def test_a_worker_that_cannot_be_started_is_unavailable(tmp_path: Path) -> None:
    kg = IsolatedKG(command=(str(tmp_path / "no-such-interpreter"),))
    for _ in range(2):
        with pytest.raises(KGUnavailableError, match="could not be started"):
            kg.call(tmp_path / "g.kuzu", "status")


def test_the_crash_message_names_the_capsule_being_ingested(tmp_path: Path) -> None:
    body = _reply({"type": "progress", "item": "01CAPSULE"}) + (
        "os.kill(os.getpid(), signal.SIGSEGV)\n"
    )
    kg, _ = _fake(tmp_path, body)
    with pytest.raises(KGUnavailableError, match="01CAPSULE"):
        kg.call(tmp_path / "g.kuzu", "ingest", {"dirs": []})


def test_a_crash_while_closing_does_not_blame_the_last_capsule(tmp_path: Path) -> None:
    body = (
        _reply({"type": "progress", "item": "01CAPSULE"})
        + _reply({"type": "closing"})
        + "os.kill(os.getpid(), signal.SIGSEGV)\n"
    )
    kg, _ = _fake(tmp_path, body)
    with pytest.raises(KGUnavailableError, match="while closing the store") as raised:
        kg.call(tmp_path / "g.kuzu", "ingest", {"dirs": []})
    assert "01CAPSULE" not in str(raised.value)


def test_a_silent_child_is_stopped_after_the_idle_timeout(tmp_path: Path) -> None:
    kg, _ = _fake(tmp_path, "time.sleep(120)\n", idle_timeout=1.0)
    started = time.monotonic()
    with pytest.raises(KGUnavailableError, match="did not respond"):
        kg.call(tmp_path / "g.kuzu", "status")
    assert time.monotonic() - started < 30


def test_a_failed_operation_is_an_error_but_does_not_disable(tmp_path: Path) -> None:
    kg, spawned = _fake(
        tmp_path, _reply({"type": "error", "kind": "op", "message": "bad query"})
    )
    for _ in range(2):
        with pytest.raises(KGOpError, match="bad query"):
            kg.call(tmp_path / "g.kuzu", "status")
    assert kg.disabled_reason is None
    assert spawned.read_text() == "xx"


def test_a_second_caller_waits_a_bounded_time(tmp_path: Path) -> None:
    body = "sys.stdin.read()\n" + _reply({"type": "result", "value": 1})
    kg, spawned = _fake(tmp_path, body, wait_timeout=0.2)
    results: list[Any] = []
    first = threading.Thread(
        target=lambda: results.append(kg.call(tmp_path / "g.kuzu", "status"))
    )
    first.start()
    while not spawned.exists():
        time.sleep(0.02)
    with pytest.raises(KGBusyError):
        kg.call(tmp_path / "g.kuzu", "status")
    # stop() closes the child's stdin: it finishes and answers rather than being killed.
    kg.stop()
    first.join(timeout=30)
    assert results == [1]
    with pytest.raises(KGBusyError, match="shutting down"):
        kg.call(tmp_path / "g.kuzu", "status")
    kg.start()
    assert kg.disabled_reason is None


def test_real_worker_round_trip_and_ordered_close(tmp_path: Path) -> None:
    pytest.importorskip("kuzu")
    from novafabric.kg.store import KGStore

    path = tmp_path / "g.kuzu"
    kg = IsolatedKG()
    kg.call(path, "init")
    assert kg.call(path, "status")["store_health"] == "ok"
    with pytest.raises(KGOpError, match="unknown"):
        kg.call(path, "no-such-op")
    # The child closed the store, so another process (this one) can open it.
    store = KGStore(path)
    store.close()
    store.close()  # idempotent


def test_ingest_stops_between_capsules_when_asked(tmp_path: Path) -> None:
    pytest.importorskip("kuzu")
    from novafabric.kg.store import KGStore
    from novafabric.kg.worker import run_op

    store = KGStore(tmp_path / "g.kuzu")
    reply = run_op(
        store,
        "ingest",
        {"dirs": [str(tmp_path / "a"), str(tmp_path / "b")]},
        progress=lambda _name: None,
        should_stop=lambda: True,
    )
    store.close()
    assert reply == {"items": [], "stopped": True}
