"""The KG worker process: one store per child, closed in order, failures contained."""
from __future__ import annotations

import json
import logging
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from novafabric.kg.isolated import (
    WORKER_COMMAND,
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


def _wait_until_retry(kg: IsolatedKG) -> None:
    """Wait for a pause to end. Fails, rather than hangs, when it never does."""
    deadline = time.monotonic() + 30
    while kg.disabled_reason is not None:
        assert time.monotonic() < deadline, f"still disabled: {kg.disabled_reason}"
        time.sleep(0.005)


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
def test_a_child_that_dies_pauses_and_is_not_restarted_inside_the_pause(
    tmp_path: Path, body: str, expected: str
) -> None:
    kg, spawned = _fake(tmp_path, body)
    with pytest.raises(KGUnavailableError, match=expected) as raised:
        kg.call(tmp_path / "g.kuzu", "status")
    assert "tried again" in str(raised.value)
    with pytest.raises(KGUnavailableError, match=expected):
        kg.call(tmp_path / "g.kuzu", "status")  # inside the pause: no new worker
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


@pytest.mark.parametrize(
    ("code", "dumped"),
    [("import ctypes; ctypes.string_at(0)", True), ("pass", False)],
)
def test_a_segfaulting_worker_writes_its_stack_to_stderr(code: str, dumped: bool) -> None:
    """The worker's interpreter options, running *code* in place of the worker."""
    options = WORKER_COMMAND[: WORKER_COMMAND.index("-m")]
    done = subprocess.run(
        [*options, "-c", code], capture_output=True, text=True, timeout=60, check=False
    )
    assert ("Fatal Python error: Segmentation fault" in done.stderr) is dumped


@pytest.mark.parametrize("present", [True, False])
def test_a_failed_worker_records_the_size_of_the_store_files(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, present: bool
) -> None:
    path = tmp_path / "g.kuzu"
    if present:
        path.write_bytes(b"x" * 7)
        (tmp_path / "g.kuzu.wal").write_bytes(b"x" * 3)
    kg, _ = _fake(tmp_path, "os.kill(os.getpid(), signal.SIGSEGV)\n")
    with caplog.at_level(logging.ERROR, logger="novafabric.kg.isolated"):
        with pytest.raises(KGUnavailableError):
            kg.call(path, "status")
    expected = "g.kuzu 7 bytes, g.kuzu.wal 3 bytes." if present else "failure: none."
    assert expected in caplog.text


def _crash_while_closing_first(spawned: Path) -> str:
    """A worker that dies closing the store the first time it runs, then behaves."""
    return (
        f"first = len(open({str(spawned)!r}).read()) == 1\n"
        "if first:\n"
        f"    print({json.dumps(json.dumps({'type': 'closing'}))}, flush=True)\n"
        "    os.kill(os.getpid(), signal.SIGSEGV)\n"
        + _reply({"type": "result", "value": "ok"})
    )


def test_a_crash_while_closing_pauses_the_graph_and_it_comes_back_by_itself(
    tmp_path: Path,
) -> None:
    spawned = tmp_path / "spawned"
    kg, _ = _fake(tmp_path, _crash_while_closing_first(spawned), close_crash_retry_s=0.4)
    path = tmp_path / "g.kuzu"

    with pytest.raises(KGUnavailableError, match="while closing the store") as raised:
        kg.call(path, "status")
    assert "SIGSEGV" in str(raised.value)
    assert "tried again" in str(raised.value)  # the server says what happens next
    assert kg.disabled_reason is not None

    with pytest.raises(KGUnavailableError, match="tried again"):
        kg.call(path, "status")  # inside the pause: no new worker
    assert spawned.read_text() == "x"

    deadline = time.monotonic() + 30
    while kg.disabled_reason is not None:
        assert time.monotonic() < deadline, "the pause never ended"
        time.sleep(0.05)
    assert kg.call(path, "status") == "ok"  # no restart of the server needed
    assert spawned.read_text() == "xx"
    assert kg.disabled_reason is None


def test_repeated_close_crashes_back_off_up_to_a_limit_and_a_success_resets_it(
    tmp_path: Path,
) -> None:
    body = _reply({"type": "closing"}) + "os.kill(os.getpid(), signal.SIGSEGV)\n"
    kg, _ = _fake(
        tmp_path, body, close_crash_retry_s=0.2, close_crash_retry_max_s=0.5
    )
    path = tmp_path / "g.kuzu"
    seen = []
    for _ in range(4):
        while kg.disabled_reason is not None:
            time.sleep(0.02)
        with pytest.raises(KGUnavailableError) as raised:
            kg.call(path, "status")
        seen.append(str(raised.value))

    assert "in 0.2s" in seen[0]
    assert "in 0.4s" in seen[1]
    assert "in 0.5s" in seen[2]  # capped
    assert "in 0.5s" in seen[3]


def test_a_crash_outside_closing_pauses_and_comes_back_by_itself(tmp_path: Path) -> None:
    spawned = tmp_path / "spawned"
    body = (
        f"first = not os.path.exists({str(spawned) + '.done'!r})\n"
        f"open({str(spawned) + '.done'!r}, 'w').write('1')\n"
        "if first:\n"
        + "".join(
            f"    {line}\n"
            for line in (
                _reply({"type": "progress", "item": "01CAPSULE"}).rstrip("\n"),
                "os.kill(os.getpid(), signal.SIGSEGV)",
            )
        )
        + _reply({"type": "result", "value": "ok"})
    )
    kg, _ = _fake(tmp_path, body, close_crash_retry_s=0.05)
    with pytest.raises(KGUnavailableError, match="01CAPSULE"):
        kg.call(tmp_path / "g.kuzu", "ingest", {"dirs": []})
    assert kg.disabled_reason is not None
    _wait_until_retry(kg)
    assert kg.call(tmp_path / "g.kuzu", "status") == "ok"  # no server restart needed


def test_a_hung_worker_pauses_and_comes_back_by_itself(tmp_path: Path) -> None:
    spawned = tmp_path / "spawned"
    body = (
        f"first = not os.path.exists({str(spawned) + '.done'!r})\n"
        f"open({str(spawned) + '.done'!r}, 'w').write('1')\n"
        "if first:\n    time.sleep(120)\n"
        + _reply({"type": "result", "value": "ok"})
    )
    kg, _ = _fake(tmp_path, body, idle_timeout=1.0, close_crash_retry_s=0.05)
    with pytest.raises(KGUnavailableError, match="did not respond"):
        kg.call(tmp_path / "g.kuzu", "status")
    _wait_until_retry(kg)
    assert kg.call(tmp_path / "g.kuzu", "status") == "ok"


def test_an_unopenable_store_pauses_and_the_detail_stays_in_the_log(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    body = _reply({"type": "error", "kind": "open", "message": "corrupt checkpoint"})
    kg, _ = _fake(tmp_path, body, close_crash_retry_s=60.0)
    with caplog.at_level("ERROR"):
        with pytest.raises(KGUnavailableError, match="could not be opened") as raised:
            kg.call(tmp_path / "g.kuzu", "status")
    assert "tried again" in str(raised.value)
    # The exception text reaches HTTP responses, so the store's detail is logged only.
    assert "corrupt checkpoint" not in str(raised.value)
    assert "corrupt checkpoint" in caplog.text


def test_consecutive_failures_past_the_limit_latch_until_restart(tmp_path: Path) -> None:
    kg, spawned = _fake(
        tmp_path,
        "os.kill(os.getpid(), signal.SIGSEGV)\n",
        close_crash_retry_s=0.01,
        close_crash_retry_max_s=0.02,
        crash_loop_limit=3,
    )
    path = tmp_path / "g.kuzu"
    for _ in range(2):
        with pytest.raises(KGUnavailableError, match="tried again"):
            kg.call(path, "status")
        _wait_until_retry(kg)
    with pytest.raises(KGUnavailableError, match="until the server restarts") as raised:
        kg.call(path, "status")  # the third failure in a row
    assert "3 failures in a row" in str(raised.value)
    time.sleep(0.1)  # far past every pause: a latch does not come back by itself
    assert kg.disabled_reason is not None
    with pytest.raises(KGUnavailableError, match="until the server restarts"):
        kg.call(path, "status")
    assert spawned.read_text() == "xxx"


def test_a_success_resets_the_failure_count(tmp_path: Path) -> None:
    spawned = tmp_path / "spawned"
    body = (
        f"n = len(open({str(spawned)!r}).read())\n"
        "if n % 2 == 1:\n    os.kill(os.getpid(), signal.SIGSEGV)\n"
        + _reply({"type": "result", "value": "ok"})
    )
    kg, _ = _fake(tmp_path, body, close_crash_retry_s=0.01, crash_loop_limit=2)
    path = tmp_path / "g.kuzu"
    for _ in range(3):  # crash, success, crash: never two in a row
        _wait_until_retry(kg)
        try:
            kg.call(path, "status")
        except KGUnavailableError as exc:
            assert "tried again" in str(exc)
    assert "until the server restarts" not in str(kg.disabled_reason or "")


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
