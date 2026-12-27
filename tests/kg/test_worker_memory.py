"""A knowledge-graph worker that takes memory without end is stopped, and says so.

The stand-in workers take at most 240 MB, and only when nothing stops them.
"""
from __future__ import annotations

import json
import logging
import shlex
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from novafabric.kg import isolated
from novafabric.kg.close_crashes import read_close_crashes
from novafabric.kg.isolated import IsolatedGraphQuery, IsolatedKG, KGUnavailableError
from novafabric.kg.worker_memory import (
    DEFAULT_MAX_MEMORY_MB,
    MAX_MEMORY_ENV,
    KGWorkerMemoryConfigError,
    resident_mb,
    resolve_max_memory_mb,
)

_LIMIT_MB = 100
needs_proc = pytest.mark.skipif(
    not Path("/proc/self/statm").exists(), reason="memory is read from /proc"
)

#: Takes 240 MB in under a second, then waits: only being stopped ends it soon.
_TAKES_MEMORY = """
held = []
for _ in range(24):
    held.append(b"x" * (10 << 20))
    time.sleep(0.02)
time.sleep(60)
"""

#: When told to, maps 64 MiB that only it has and writes to every page.
_MAPS_64_MIB = """
import mmap, sys
print("started", flush=True)
sys.stdin.readline()
held = mmap.mmap(-1, 64 << 20, flags=mmap.MAP_PRIVATE | mmap.MAP_ANONYMOUS)
for page in range(0, len(held), mmap.PAGESIZE):
    held[page] = 1
print("holds", flush=True)
sys.stdin.readline()
"""


def _say(message: dict[str, Any]) -> str:
    return f"print({json.dumps(message)!r}, flush=True)\n"


def _script(tmp_path: Path, first: str, later: str = "") -> tuple[str, ...]:
    """A worker that runs *first* when it is started first, and *later* from then on."""
    started = tmp_path / "started"
    script = tmp_path / "stand_in.py"
    script.write_text(
        "import os, sys, time\n"
        f"again = os.path.exists({str(started)!r})\n"
        f"open({str(started)!r}, 'a').write('x')\n"
        "sys.stdin.readline()\n"
        f"exec({later!r} if again else {first!r})\n",
        encoding="utf-8",
    )
    return (sys.executable, "-I", str(script))


@needs_proc
def test_a_worker_over_the_limit_is_stopped_soon_and_the_user_is_told_to_rebuild(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    body = _say({"type": "closing"}) + _TAKES_MEMORY
    kg = IsolatedKG(command=_script(tmp_path, body), max_memory_mb=_LIMIT_MB)
    path = tmp_path / "g.kuzu"

    started = time.monotonic()
    with caplog.at_level(logging.ERROR, logger="novafabric.kg.isolated"):
        with pytest.raises(KGUnavailableError) as raised:
            kg.call(path, "status")

    assert time.monotonic() - started < 30  # not the 60 s it would stay
    text = str(raised.value)
    assert f"more than {_LIMIT_MB} MiB of memory ({MAX_MEMORY_ENV})" in text
    assert "while closing the store" in text
    assert "SIGKILL" not in text and "did not respond" not in text
    assert "tried again" in text and kg.disabled_reason is not None
    assert f"nova kg init --path {path}" in caplog.text


@needs_proc
def test_the_command_to_rebuild_names_the_store_as_one_word(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    kg = IsolatedKG(command=_script(tmp_path, _TAKES_MEMORY), max_memory_mb=_LIMIT_MB)
    path = tmp_path / "my graph; $(x)" / "g.kuzu"
    path.parent.mkdir()

    with caplog.at_level(logging.ERROR, logger="novafabric.kg.isolated"):
        with pytest.raises(KGUnavailableError):
            kg.call(path, "status")

    assert f"`nova kg init --path {shlex.quote(str(path))}`" in caplog.text


@needs_proc
def test_a_finished_write_is_kept_and_the_stop_is_counted_as_a_close_crash(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    first = _say({"type": "closing", "value": "written"}) + _TAKES_MEMORY
    healthy = _say({"type": "result", "value": {"store_health": "ok"}})
    kg = IsolatedKG(command=_script(tmp_path, first, healthy), max_memory_mb=_LIMIT_MB)
    path = tmp_path / "g.kuzu"

    with caplog.at_level(logging.ERROR, logger="novafabric.kg.isolated"):
        assert kg.call(path, "ingest", {"dirs": []}) == "written"

    assert kg.disabled_reason is None
    assert (tmp_path / "started").read_text() == "xx"
    crashes = read_close_crashes(path)
    assert crashes is not None and crashes.count == 1
    assert "MiB of memory" in caplog.text
    assert f"nova kg init --path {path}" in caplog.text


@needs_proc
def test_a_store_that_takes_the_memory_again_when_read_pauses_the_graph(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(isolated, "CLOSE_CHECK_ATTEMPTS", 1)
    first = _say({"type": "closing", "value": "written"}) + _TAKES_MEMORY
    kg = IsolatedKG(
        command=_script(tmp_path, first, _TAKES_MEMORY), max_memory_mb=_LIMIT_MB
    )
    with pytest.raises(KGUnavailableError, match="could not read the store"):
        kg.call(tmp_path / "g.kuzu", "ingest", {"dirs": []})
    assert kg.disabled_reason is not None


@needs_proc
def test_a_purge_whose_worker_is_stopped_is_never_reported_done(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.retention.derived import forget_in_knowledge_graph, graph_entry

    store = tmp_path / "g.kuzu"
    store.touch()
    capsule = tmp_path / "runs" / "r1"
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text("run_id: r1\n", encoding="utf-8")
    monkeypatch.setenv("NOVA_KG_PATH", str(store))
    monkeypatch.setattr(isolated, "resolve_max_memory_mb", lambda: _LIMIT_MB)
    # As the real worker: an erasure sends no value before the store is closed.
    monkeypatch.setattr(
        isolated, "WORKER_COMMAND",
        _script(tmp_path, _say({"type": "closing"}) + _TAKES_MEMORY),
    )
    with pytest.raises(KGUnavailableError, match="MiB of memory"):
        forget_in_knowledge_graph([graph_entry(capsule)])
    assert (tmp_path / "started").read_text() == "x"


@needs_proc
def test_a_temporary_graph_over_the_limit_fails_only_its_own_request(tmp_path: Path) -> None:
    kg = IsolatedGraphQuery(command=_script(tmp_path, _TAKES_MEMORY), max_memory_mb=_LIMIT_MB)
    with pytest.raises(KGUnavailableError, match="MiB of memory"):
        kg.call(tmp_path / "g.kuzu", "attack_path")
    assert kg.disabled_reason is None


def test_where_memory_cannot_be_read_there_is_no_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(isolated, "resident_mb", lambda _pid: None)
    body = "time.sleep(0.5)\n" + _say({"type": "result", "value": "ok"})
    kg = IsolatedKG(command=_script(tmp_path, body), max_memory_mb=1)
    assert kg.call(tmp_path / "g.kuzu", "status") == "ok"


@needs_proc
def test_resident_memory_follows_what_a_process_holds() -> None:
    """Measured on a process that does nothing else.

    In the test process, 64 MiB of bytes can go into memory that earlier tests freed and
    malloc kept, which is resident already, so nothing grows. A new mapping is always new.
    """
    with subprocess.Popen(
        [sys.executable, "-I", "-c", _MAPS_64_MIB],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    ) as holder:
        assert holder.stdin is not None and holder.stdout is not None
        try:
            assert holder.stdout.readline() == "started\n"
            before = resident_mb(holder.pid)
            holder.stdin.write("\n")
            holder.stdin.flush()
            assert holder.stdout.readline() == "holds\n"
            after = resident_mb(holder.pid)
        finally:
            holder.kill()
    assert before is not None and after is not None
    assert 40 < after - before < 100, (before, after)
    assert resident_mb(2**30) is None  # no such process


@pytest.mark.parametrize(
    ("raw", "expected"), [("", DEFAULT_MAX_MEMORY_MB), (" 800 ", 800), ("512", 512)]
)
def test_the_variable_sets_the_limit(
    monkeypatch: pytest.MonkeyPatch, raw: str, expected: int
) -> None:
    monkeypatch.setenv(MAX_MEMORY_ENV, raw)
    assert resolve_max_memory_mb() == expected


@pytest.mark.parametrize("raw", ["2GB", "-1", "1.5", "0", "511", "9" * 5000, "٨٠٠"])
def test_a_wrong_value_is_refused_by_name(monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
    monkeypatch.setenv(MAX_MEMORY_ENV, raw)
    with pytest.raises(KGWorkerMemoryConfigError, match=MAX_MEMORY_ENV) as raised:
        IsolatedKG()
    assert "512" in str(raised.value) and len(str(raised.value)) < 200


def test_nova_serve_refuses_a_wrong_value_before_binding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("uvicorn")
    from typer.testing import CliRunner

    from novafabric.cli.main import app

    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv(MAX_MEMORY_ENV, "2GB")
    runs = tmp_path / "runs"
    runs.mkdir()
    with patch("uvicorn.run") as run:
        result = CliRunner().invoke(
            app, ["serve", "--experimental", "--capsule-dir", str(runs), "--no-browser"]
        )
    assert result.exit_code == 2, result.output
    assert MAX_MEMORY_ENV in result.output
    run.assert_not_called()


@needs_proc
def test_a_long_ingest_ends_between_capsules_before_it_reaches_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kuzu keeps memory for each new edge until it closes: a healthy batch grows too."""
    pytest.importorskip("kuzu")
    dirs = []
    for name in ("r1", "r2", "r3"):
        capsule = tmp_path / name
        capsule.mkdir()
        (capsule / "capsule.yaml").write_text(f"run_id: {name}\n", encoding="utf-8")
        event = {"event_type": "ModelCallCompleted", "agent_id": name, "model_id": "m",
                 "capsule_id": name}
        (capsule / "events.jsonl").write_text(json.dumps(event) + "\n", encoding="utf-8")
        dirs.append(str(capsule))
    path = tmp_path / "g.kuzu"

    whole = IsolatedKG().call(path, "ingest", {"dirs": dirs[:2]})
    assert [item["dir"] for item in whole["items"]] == dirs[:2]  # far below the default

    monkeypatch.setattr(isolated, "BATCH_SHARE", 400)  # a share any worker is over
    part = IsolatedKG().call(path, "ingest", {"dirs": dirs})
    assert [item["dir"] for item in part["items"]] == dirs[:1]
    assert part["stopped"] is False  # the server did not ask for it: it goes on
