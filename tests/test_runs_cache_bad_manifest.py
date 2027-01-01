"""One unreadable capsule.yaml must not stop the runs index (build_runs_index).

The serve watcher polls with ``build_runs_index``; an exception from one capsule
aborted the whole pass, and since that capsule was never inserted the next poll
met it again, so every capsule after it stayed unlisted.
"""
from __future__ import annotations

import json
import logging
import sqlite3
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.query.content_index import ensure_content_index, index_docs, reindex
from novafabric.registry.runs_cache import (
    build_runs_index,
    ensure_runs_cache,
    query_runs_page,
    upsert_run,
)
from novafabric.serve.capsule_loader import list_run_summaries
from novafabric.serve.capsule_watcher import CapsuleWatcher


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    ensure_runs_cache(conn)
    return conn


def _good(base: Path, run_id: str) -> None:
    d = base / run_id
    d.mkdir(parents=True)
    (d / "capsule.yaml").write_text(
        yaml.safe_dump({"run_id": run_id, "status": "ok", "created_at": "2026-12-11T10:00:00Z"})
    )


def _bad(base: Path, name: str, raw: bytes) -> None:
    d = base / name
    d.mkdir(parents=True)
    (d / "capsule.yaml").write_bytes(raw)


def _ids(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute("SELECT run_id FROM runs_cache").fetchall()}


@pytest.mark.parametrize(
    "raw",
    [
        pytest.param(b"run_id: \xff\xfe broken\n", id="not-utf8"),
        pytest.param(b"- just\n- a list\n", id="top-level-list"),
        pytest.param(b"plain scalar\n", id="top-level-scalar"),
        pytest.param(b"run_id: [unclosed\n", id="yaml-error"),
    ],
)
def test_bad_capsule_is_skipped_and_the_rest_indexed(
    tmp_path: Path, raw: bytes, caplog: pytest.LogCaptureFixture
) -> None:
    _good(tmp_path, "01AAA")
    _bad(tmp_path, "01BBB", raw)
    _good(tmp_path, "01CCC")
    conn = _conn()

    with caplog.at_level(logging.WARNING, logger="novafabric.registry.runs_cache"):
        inserted = build_runs_index(tmp_path, conn, incremental=False)

    assert inserted == 2
    assert _ids(conn) == {"01AAA", "01CCC"}
    assert "x" not in _ids(conn)


def test_unreadable_capsule_is_named_in_the_log(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _bad(tmp_path, "01BBB", b"run_id: \xff\n")
    conn = _conn()

    with caplog.at_level(logging.WARNING, logger="novafabric.registry.runs_cache"):
        assert build_runs_index(tmp_path, conn) == 0

    messages = [r.getMessage() for r in caplog.records]
    assert any("01BBB" in m and "skipped" in m for m in messages), messages


def test_incremental_poll_reaches_capsules_after_a_bad_one(tmp_path: Path) -> None:
    """Two polls: the bad capsule stays out, a capsule added later still lands."""
    _bad(tmp_path, "01AAA", b"- not a mapping\n")
    conn = _conn()
    assert build_runs_index(tmp_path, conn, incremental=True) == 0

    _good(tmp_path, "01ZZZ")
    assert build_runs_index(tmp_path, conn, incremental=True) == 1
    assert _ids(conn) == {"01ZZZ"}


def test_missing_manifest_is_still_skipped_silently(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Edge: a dir without capsule.yaml is not a capsule; no warning for it."""
    (tmp_path / "not-a-capsule").mkdir()
    _good(tmp_path, "01AAA")
    conn = _conn()

    with caplog.at_level(logging.WARNING, logger="novafabric.registry.runs_cache"):
        assert build_runs_index(tmp_path, conn) == 1

    assert not [r for r in caplog.records if "not-a-capsule" in r.getMessage()]


@pytest.mark.parametrize(
    ("raw", "listed_as", "field"),
    [
        (b"run_id: x\nstatus: {nested: mapping}\n", "x", "status"),
        (b"run_id: x\ncreated_at: {nested: mapping}\n", "x", "created_at"),
        (b"run_id: x\nexit_code: 99999999999999999999999\n", "x", "exit_code"),
        (b"run_id: x\nduration_ms: [1]\n", "x", "duration_ms"),
        (b"run_id: x\ncommand: !!binary aGk=\n", "x", "command_json"),
        # An id the index cannot hold gives way to the name of the directory.
        (b'run_id: "\\ud800"\n', "01BBB", "run_id"),
        # A list or mapping names no run: its printed form is not an id anyone can ask for.
        (b"run_id: [a, b]\n", "01BBB", "run_id"),
        (b"run_id: {a: 1}\n", "01BBB", "run_id"),
        (b"run_id: []\n", "01BBB", "run_id"),
        (b"run_id: {}\n", "01BBB", "run_id"),
        (b"run_id: !!set {a: null}\n", "01BBB", "run_id"),
    ],
)
def test_a_value_the_index_cannot_hold_lists_the_run_as_unreadable(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    raw: bytes,
    listed_as: str,
    field: str,
) -> None:
    _good(tmp_path, "01AAA")
    _bad(tmp_path, "01BBB", raw)
    _good(tmp_path, "01CCC")
    conn = _conn()

    with caplog.at_level(logging.WARNING, logger="novafabric.registry.runs_cache"):
        assert build_runs_index(tmp_path, conn, incremental=False) == 3

    assert _ids(conn) == {"01AAA", listed_as, "01CCC"}
    row = conn.execute("SELECT * FROM runs_cache WHERE run_id = ?", (listed_as,)).fetchone()
    assert row["status"] == "unreadable"
    assert row["model_call_count"] is None  # not a run that made no calls
    assert row["capsule_path"] == str((tmp_path / "01BBB").resolve())
    messages = [r.getMessage() for r in caplog.records]
    assert any("01BBB" in m and "unreadable" in m and field in m for m in messages), messages


#: An integer that YAML reads and ``str()`` refuses: hexadecimal has no digit limit.
HUGE = "0x1" + "0" * 5000
BINARY = "!!binary /w=="


def _rows(conn: sqlite3.Connection) -> dict[str, object]:
    return {r[0]: r[1] for r in conn.execute("SELECT run_id, status FROM runs_cache").fetchall()}


@pytest.mark.parametrize(
    "line",
    [
        pytest.param(f"run_id: {HUGE}", id="huge-run-id"),
        pytest.param(f"run_id: [{HUGE}]", id="huge-in-run-id-list"),
        pytest.param(f"run_id: {BINARY}", id="binary-run-id"),
        pytest.param(f"created_at: {HUGE}", id="huge-created-at"),
        pytest.param(f"finished_at: {HUGE}", id="huge-finished-at"),
        pytest.param(f"status: {BINARY}", id="binary-status"),
        pytest.param(f"created_at: {BINARY}", id="binary-created-at"),
        pytest.param(f"novafabric_version: {BINARY}", id="binary-version"),
    ],
)
def test_bytes_and_long_numbers_list_the_run_as_unreadable(
    tmp_path: Path, line: str
) -> None:
    _good(tmp_path, "01AAA")
    _bad(tmp_path, "01BBB", line.encode() + b"\n")
    _good(tmp_path, "01CCC")
    conn = _conn()

    assert build_runs_index(tmp_path, conn, incremental=False) == 3
    assert _rows(conn) == {"01AAA": "ok", "01BBB": "unreadable", "01CCC": "ok"}


@pytest.mark.parametrize(
    "value",
    [pytest.param(int(HUGE, 16), id="huge"), pytest.param(b"\xff", id="binary")],
)
@pytest.mark.parametrize("field", ["status", "created_at", "finished_at", "command"])
def test_writing_one_row_keeps_no_value_the_index_cannot_hold(
    tmp_path: Path, field: str, value: object
) -> None:
    conn = _conn()
    summary = {
        "run_id": "01BBB",
        "status": "ok",
        field: [value] if field == "command" else value,
        "capsule_path": str(tmp_path / "01BBB"),
    }

    assert upsert_run(conn, summary) is False
    assert _rows(conn) == {"01BBB": "unreadable"}


def test_a_stored_binary_value_is_answered_as_text(tmp_path: Path) -> None:
    """A row an earlier release wrote: an incremental poll never reads its capsule again."""
    conn = _conn()
    conn.execute(
        "INSERT INTO runs_cache (run_id, status, command_json, capsule_path) VALUES (?,?,?,?)",
        ("01BBB", b"\xff", "[]", str(tmp_path)),
    )
    page = query_runs_page(conn)
    assert page[0]["status"] == "\ufffd"


@pytest.mark.parametrize("line", [f"run_id: {HUGE}", f"run_id: {BINARY}"], ids=["huge", "binary"])
def test_reindexing_search_reads_past_a_run_id_it_cannot_spell(
    tmp_path: Path, line: str
) -> None:
    _bad(tmp_path, "01AAA", line.encode() + b"\n")
    _good(tmp_path, "01CCC")
    conn = sqlite3.connect(":memory:")

    stats = reindex(conn, tmp_path)

    assert stats.indexed == 2
    ids = {r[0] for r in conn.execute("SELECT run_id FROM capsule_index_state")}
    assert ids == {"01AAA", "01CCC"}


@pytest.mark.parametrize(
    "line",
    [f"run_id: {HUGE}", f"status: {BINARY}", "run_id: [a, b]", "run_id: {a: 1}"],
    ids=["huge-run-id", "binary-status", "list-run-id", "mapping-run-id"],
)
def test_the_watcher_lists_such_a_run_as_unreadable(tmp_path: Path, line: str) -> None:
    store = tmp_path / "capsules"
    database = tmp_path / "registry.db"
    store.mkdir()
    watcher = CapsuleWatcher(store, db_path=database, backend="polling")
    try:
        _bad(store, "01BBB", line.encode() + b"\n")
        assert watcher._index_capsule(store / "01BBB")[0]
    finally:
        watcher.close()
    conn = sqlite3.connect(database)
    try:
        assert _rows(conn) == {"01BBB": "unreadable"}
    finally:
        conn.close()


@pytest.mark.parametrize("incremental", [True, False], ids=["poll", "reindex"])
def test_a_row_listed_under_the_text_of_a_list_is_replaced(
    tmp_path: Path, incremental: bool
) -> None:
    """An earlier release listed the text of a list as the id: one capsule keeps one row."""
    _bad(tmp_path, "01BBB", b"run_id: [a, b]\nstatus: ok\n")
    conn = _conn()
    conn.execute(
        "INSERT INTO runs_cache (run_id, status, capsule_path) VALUES (?,?,?)",
        ("['a', 'b']", "ok", str((tmp_path / "01BBB").resolve())),
    )
    ensure_content_index(conn)
    index_docs(conn, "['a', 'b']", [])

    build_runs_index(tmp_path, conn, incremental=incremental)

    assert _rows(conn) == {"01BBB": "unreadable"}
    ids = {r[0] for r in conn.execute("SELECT run_id FROM capsule_index_state")}
    assert ids == {"01BBB"}


#: A surrogate has no UTF-8 form; YAML reads this escape as one.
SURROGATE = r'"a\ud800"'
UNREADABLE = "unreadable"
COUNTS = ["model_call_count", "tool_call_count", "mutating_tool_count"]


def _listed_row(tmp_path: Path, line: str) -> dict[str, Any]:
    """Index *line* between two good capsules and return its row as a page answers it."""
    _good(tmp_path, "01AAA")
    _bad(tmp_path, "01BBB", line.encode() + b"\n")
    _good(tmp_path, "01CCC")
    conn = _conn()

    assert build_runs_index(tmp_path, conn, incremental=False) == 3

    page = query_runs_page(conn)
    json.dumps(page, ensure_ascii=False, allow_nan=False).encode()  # an answer carries it
    rows = {row["run_id"]: row for row in page}
    assert set(rows) == {"01AAA", "01BBB", "01CCC"}
    return rows["01BBB"]


@pytest.mark.parametrize(
    "field",
    ["status", "created_at", "finished_at", "duration_ms", "exit_code", "novafabric_version"],
)
def test_a_surrogate_is_listed_replaced(tmp_path: Path, field: str) -> None:
    assert _listed_row(tmp_path, f"{field}: {SURROGATE}")[field] == "a\ufffd"


@pytest.mark.parametrize(
    ("line", "command"),
    [
        (f"command: [{SURROGATE}]", ["a\ufffd"]),
        # A command that is no list is answered as one word, which every reader can join.
        (f"command: {{{SURROGATE}: {SURROGATE}}}", ["{'a\ufffd': 'a\ufffd'}"]),
        ("command: {a: 1}", ["{'a': 1}"]),
    ],
    ids=["surrogate-token", "surrogate-mapping", "mapping"],
)
def test_a_command_the_index_can_hold_is_listed(
    tmp_path: Path, line: str, command: object
) -> None:
    assert _listed_row(tmp_path, line)["command"] == command


@pytest.mark.parametrize("field", COUNTS)
@pytest.mark.parametrize(
    "value", [SURROGATE, "{a: 1}", HUGE], ids=["surrogate", "mapping", "huge"]
)
def test_such_a_count_is_unknown(tmp_path: Path, field: str, value: str) -> None:
    row = _listed_row(tmp_path, f"{field}: {value}")
    assert row[field] is None
    assert row["status"] != UNREADABLE


@pytest.mark.parametrize(
    "line",
    [
        "finished_at: {a: 1}",
        "duration_ms: {a: 1}",
        "exit_code: {a: 1}",
        "novafabric_version: {a: 1}",
        f"duration_ms: {HUGE}",
        f"exit_code: {HUGE}",
        f"novafabric_version: {HUGE}",
        f"command: [{HUGE}]",
    ],
    ids=lambda line: line.replace(HUGE, "huge"),
)
def test_a_mapping_or_long_number_lists_the_run_as_unreadable(
    tmp_path: Path, line: str
) -> None:
    assert _listed_row(tmp_path, line)["status"] == UNREADABLE


def test_a_decimal_integer_yaml_cannot_read_is_skipped_and_named(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Past Python's digit limit the manifest does not load, and the log says why."""
    _bad(tmp_path, "01BBB", b"exit_code: " + b"9" * 5000 + b"\n")
    conn = _conn()

    with caplog.at_level(logging.WARNING, logger="novafabric.registry.runs_cache"):
        assert build_runs_index(tmp_path, conn) == 0

    messages = [r.getMessage() for r in caplog.records]
    assert any("01BBB" in m and "impossible value" in m for m in messages), messages


@pytest.mark.parametrize("line", ["run_id: null", "run_id:", "run_id: ''"])
@pytest.mark.parametrize("incremental", [True, False], ids=["poll", "reindex"])
def test_a_manifest_that_names_no_run_id_is_listed_under_its_directory(
    tmp_path: Path, line: str, incremental: bool
) -> None:
    for name in ("01BBB", "01CCC"):  # two of them: neither holds the other's row
        _bad(tmp_path, name, f"{line}\nstatus: ok\n".encode())
    conn = _conn()

    assert build_runs_index(tmp_path, conn, incremental=incremental) == 2

    assert _rows(conn) == {"01BBB": "ok", "01CCC": "ok"}
    scanned = {summary["run_id"] for summary in list_run_summaries(tmp_path)}
    assert scanned == {"01BBB", "01CCC"}


def test_the_watcher_lists_a_null_run_id_under_its_directory(tmp_path: Path) -> None:
    store = tmp_path / "capsules"
    database = tmp_path / "registry.db"
    store.mkdir()
    watcher = CapsuleWatcher(store, db_path=database, backend="polling")
    try:
        _bad(store, "01BBB", b"run_id: null\nstatus: ok\n")
        assert watcher._index_capsule(store / "01BBB")[0]
    finally:
        watcher.close()
    conn = sqlite3.connect(database)
    try:
        assert _rows(conn) == {"01BBB": "ok"}
    finally:
        conn.close()


@pytest.mark.parametrize(
    ("line", "listed_before"), [("run_id: null", "None"), ("run_id: ''", "")]
)
@pytest.mark.parametrize("incremental", [True, False], ids=["poll", "reindex"])
def test_a_row_listed_under_the_text_of_no_run_id_is_replaced(
    tmp_path: Path, line: str, listed_before: str, incremental: bool
) -> None:
    """An earlier release listed "None" or an empty id: one capsule keeps one row."""
    _bad(tmp_path, "01BBB", f"{line}\nstatus: ok\n".encode())
    conn = _conn()
    conn.execute(
        "INSERT INTO runs_cache (run_id, status, capsule_path) VALUES (?,?,?)",
        (listed_before, "ok", str((tmp_path / "01BBB").resolve())),
    )
    ensure_content_index(conn)
    index_docs(conn, listed_before, [])

    build_runs_index(tmp_path, conn, incremental=incremental)

    assert _rows(conn) == {"01BBB": "ok"}
    ids = {r[0] for r in conn.execute("SELECT run_id FROM capsule_index_state")}
    assert ids == {"01BBB"}
