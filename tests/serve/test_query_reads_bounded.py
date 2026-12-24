"""The query index behind the dashboard: one request scans a bounded part of the store.

An aggregate over more than that is refused (a total over some of the runs is not a
total); a list of runs or values is cut and says so.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from novafabric.query import cache  # noqa: E402
from novafabric.serve import query_reads  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "query-limit-" + "token-0123456789abcdefABCDEF"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
SHARED = {"loopback_bind": False}
JOB = "nova-query-index"


def _run(tmp_path: Path, name: str, *, calls: int = 1, days_ago: float = 0, **extra: str) -> Path:
    cdir = tmp_path / "runs" / name
    cdir.mkdir(parents=True)
    created = datetime.now(timezone.utc) - timedelta(days=days_ago, minutes=5)
    lines = [f"run_id: {name}", "status: success", f"created_at: '{created.isoformat()}'"]
    lines += [f"{key}: {value}" for key, value in extra.items()]
    (cdir / "capsule.yaml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    record = json.dumps({"gen_ai.response.model": f"model-{name}", "duration_ms": 1}) + "\n"
    (cdir / "model-calls.jsonl").write_text(record * calls, encoding="utf-8")
    os.utime(cdir, (created.timestamp(), created.timestamp()))
    return cdir


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_SERVER_ALLOWED_HOSTS", "127.0.0.1")
    widgets = tmp_path / "home" / "dashboards"
    widgets.mkdir(parents=True)
    widget = {
        "$novafabricWidget": True,
        "version": 1,
        "id": "runs",
        "title": "Runs",
        "query": {"select": ["count()"], "since": "7d"},
        "presentation": {"chart": "table"},
    }
    (widgets / "runs.widget.json").write_text(json.dumps(widget), encoding="utf-8")
    return tmp_path


def _client(tmp_path: Path, **options: Any) -> TestClient:
    app = create_app(
        token=TOKEN,
        capsule_dir=tmp_path / "runs",
        db_path=tmp_path / "registry.db",
        static_dir=None,
        **{**SHARED, **options},
    )
    return TestClient(app, base_url="http://127.0.0.1")


def _query(client: TestClient, **query: Any) -> Any:
    document = json.dumps({"select": ["count()"], **query})
    return client.post("/api/query", json={"q": document}, headers=AUTH)


def _get(client: TestClient, url: str) -> Any:
    return client.get(url, headers=AUTH)


def _count(answer: Any) -> int:
    assert answer.status_code == 200, answer.text
    rows = answer.json()["rows"]
    return rows[0]["count()"] if rows else 0


def test_a_query_over_too_many_runs_is_refused_and_a_list_of_them_is_cut(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("a", "b", "c"):
        _run(home, name)
    monkeypatch.setattr(query_reads, "MAX_QUERY_RUNS", 3)
    client = _client(home)
    assert _count(_query(client)) == 3
    assert _count(_get(client, "/api/dashboard-widgets/runs/data")) == 3
    assert _get(client, "/api/filter/runs").json()["complete"] is True
    values = _get(client, "/api/filter/suggest?dimension=model").json()
    assert (len(values["values"]), values["truncated"]) == (3, False)
    assert "incomplete_reasons" not in values

    monkeypatch.setattr(query_reads, "MAX_QUERY_RUNS", 2)
    for over in (_query(client), _get(client, "/api/dashboard-widgets/runs/data")):
        assert over.status_code == 422, over.text
        assert "3 runs" in over.json()["detail"] and "nova query" in over.json()["detail"]
    runs = _get(client, "/api/filter/runs").json()
    assert [item["run_id"] for item in runs["items"]] == ["c", "b"]
    assert (runs["truncated"], runs["complete"]) == (True, False)
    assert "at most 2" in runs["incomplete_reasons"][0]
    values = _get(client, "/api/filter/suggest?dimension=model").json()
    assert (values["values"], values["truncated"]) == (["model-b", "model-c"], True)
    assert values["incomplete_reasons"] == runs["incomplete_reasons"]

    assert _count(_query(_client(home, loopback_bind=True))) == 3  # local: no limit


def test_the_model_calls_of_one_query_are_limited(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _run(home, "a", calls=6)
    _run(home, "b", calls=4)
    client = _client(home)
    monkeypatch.setattr(query_reads, "MAX_QUERY_ROWS", 10)
    assert _count(_query(client)) == 2
    monkeypatch.setattr(query_reads, "MAX_QUERY_ROWS", 9)
    over = _query(client)
    assert over.status_code == 422 and "more than 9 model calls" in over.json()["detail"]
    runs = _get(client, "/api/filter/runs").json()
    assert [item["run_id"] for item in runs["items"]] == ["b"]
    assert runs["truncated"] and "only the latest" in runs["incomplete_reasons"][0]


def test_runs_from_before_the_window_do_not_count(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _run(home, "old", days_ago=30, parent_run_id="new")
    _run(home, "new")
    monkeypatch.setattr(query_reads, "MAX_QUERY_RUNS", 1)
    client = _client(home)
    assert _count(_query(client, since="7d")) == 1
    assert _query(client).status_code == 422
    # A tree can hold runs from before the window, so none is left unread.
    assert _query(client, since="7d", scope="tree").status_code == 422
    monkeypatch.setattr(query_reads, "MAX_QUERY_RUNS", 2)
    tree = _query(client, since="7d", scope="tree").json()["tree_scope"]
    assert tree["capsules_selected"] == 2 and "outside" in tree["incomplete_reasons"][0]


def _both_counts(client: TestClient) -> tuple[int, int]:
    runs = _get(client, "/api/filter/runs?since=7d").json()
    assert runs["complete"] is True, runs
    return runs["matched"], _count(_query(client, since="7d"))


def test_the_date_of_a_folder_does_not_decide_what_is_in_the_window(home: Path) -> None:
    now = datetime.now(timezone.utc).timestamp()
    for name, written in (("a", 315532800.0), ("b", now + 40 * 86400), ("c", now)):
        cdir = _run(home, name)
        for path in (*cdir.iterdir(), cdir):  # as after a copy or a restore
            os.utime(path, (written, written))
    cdir = _run(home, "before", days_ago=30)
    os.utime(cdir, (now, now))
    assert _both_counts(_client(home)) == (3, 3)


def test_a_run_whose_date_is_not_certain_is_read(home: Path) -> None:
    now = datetime.now(timezone.utc)
    old, new = ((now - timedelta(days=days)).isoformat() for days in (30, 1))
    manifests = {
        "json": json.dumps({"created_at": new}),
        "double": f'created_at: "{new}"\n',
        "flow": f"{{created_at: '{new}'}}\n",
        "quoted-key": f"\"created_at\": '{new}'\nnote: \"a\n\ncreated_at: '{old}'\n\n  \"\n",
        "explicit": f"? created_at\n: '{new}'\n",
        "twice": f"created_at: '{old}'\ncreated_at: '{new}'\n",
        "comment": f"created_at: '{new}' # when\n",
        "large": f"created_at: '{new}'\nnote: {'x' * (1024 * 1024)}\n",
        "broken": "created_at: [\n",
        "indented": f"# a run\n  created_at: '{new}'\n  note: 'a\n\ncreated_at: ''{old}'' '\n",
        "inside": f" note: 'a\n\ncreated_at: \"{old}\"\n\nb: c'\n created_at: '{new}'\n",
        "unparsable": f" note: [\ncreated_at: '{old}'\n",
    }
    for name, text in manifests.items():
        cdir = _run(home, name, days_ago=30)
        (cdir / "capsule.yaml").write_text(text, encoding="utf-8")
        if name == "json":
            (cdir / "capsule.yaml").rename(cdir / "capsule.json")
        os.utime(cdir, (0, 0))
    client = _client(home)
    listed = _get(client, "/api/filter/runs?since=7d").json()
    unusable = listed["unusable_capsules"]["capsule_ids"]
    assert listed["complete"] is False and {"broken", "unparsable"} <= set(unusable)
    assert listed["matched"] + len(unusable) == len(manifests), listed
    assert _count(_query(client, since="7d")) == listed["matched"] >= 6


def test_an_old_run_with_a_broken_manifest_is_named(home: Path) -> None:
    broken = {
        "syntax": "tags: [a\nnote: b\n",
        "alias": "tag: *nowhere\n",
        "date": "note: 2026-13-45\n",
        "tag": "note: !!python/none x\n",
        "two": "---\nnote: b\n",
        "nested": "note: " + "[" * 150 + "]" * 150 + "\n",
    }
    for name, rest in broken.items():
        with (_run(home, name, days_ago=30) / "capsule.yaml").open("a") as manifest:
            manifest.write(rest)
    _run(home, "old", days_ago=30)
    _run(home, "new")
    client = _client(home)
    runs = _get(client, "/api/filter/runs?since=7d").json()
    assert (runs["matched"], runs["complete"]) == (1, False)
    assert sorted(runs["unusable_capsules"]["capsule_ids"]) == sorted(broken)
    answer = _query(client, since="7d")
    assert _count(answer) == 1 and answer.json()["unusable_capsules"]["total"] == len(broken)


def test_the_dates_of_runs_are_kept_for_the_next_server(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, days_ago in (("a", 30), ("b", 30), ("c", 0)):
        _run(home, name, days_ago=days_ago)
    read: list[str] = []
    dates_of = cache.run_dates_of
    monkeypatch.setattr(
        cache, "run_dates_of", lambda cdir, stamp: read.append(cdir.name) or dates_of(cdir, stamp)
    )
    assert _both_counts(_client(home)) == (1, 1)
    assert sorted(read) == ["a", "b", "c"]
    read.clear()
    assert _both_counts(_client(home)) == (1, 1) and read == []

    def kept() -> list[str]:
        with contextlib.closing(sqlite3.connect(cache.cache_db_path())) as conn:
            return [Path(row[0]).name for row in conn.execute("SELECT * FROM run_dates")]

    # A changed manifest is read again, and nothing is kept of a run that is gone.
    manifest = home / "runs" / "a" / "capsule.yaml"
    dated = (home / "runs" / "c" / "capsule.yaml").read_text(encoding="utf-8")
    manifest.write_text(dated.replace(": c", ": a"), encoding="utf-8")
    shutil.rmtree(home / "runs" / "b")
    assert _both_counts(_client(home)) == (2, 2) and read == ["a"]
    assert kept() == ["a", "c"]
    with contextlib.closing(sqlite3.connect(cache.cache_db_path())) as conn, conn:
        cache.forget_capsule(conn, home / "runs" / "a")
    assert kept() == ["c"]

    # Without a usable file the manifests are read again.
    cache.cache_db_path().write_bytes(b"not a database" * 100)
    read.clear()
    assert _both_counts(_client(home)) == (2, 2) and sorted(read) == ["a", "c"]


def test_a_run_is_dated_by_its_manifest_of_today(home: Path) -> None:
    cdir = _run(home, "a", days_ago=30)
    client = _client(home)
    assert _both_counts(client) == (0, 0)
    manifest = (_run(home, "b") / "capsule.yaml").read_text(encoding="utf-8")
    (cdir / "capsule.yaml").write_text(manifest.replace(": b", ": a"), encoding="utf-8")
    assert _both_counts(client) == (2, 2)


def _wait_for_the_job() -> None:
    for thread in threading.enumerate():
        if thread.name == JOB:
            thread.join(timeout=30)


def test_the_first_refusal_starts_one_job_that_indexes_the_rest(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("a", "b", "c", "d", "e"):
        _run(home, name)
    monkeypatch.setattr(query_reads, "MAX_NEW_RUNS", 2)
    client = _client(home)
    go_on, jobs = threading.Event(), []
    scan_capsule = cache.scan_capsule

    def held(capsule_dir: Path) -> Any:
        if threading.current_thread().name == JOB:
            if capsule_dir.name == "c":
                jobs.append(threading.current_thread())
            elif capsule_dir.name == "e":
                assert go_on.wait(30)
        return scan_capsule(capsule_dir)

    monkeypatch.setattr(cache, "scan_capsule", held)
    first = _query(client)
    assert (first.status_code, first.headers["Retry-After"]) == (503, "1")
    assert first.json()["indexing"] == {"done": 2, "total": 5}
    assert "2 of 5 runs" in first.json()["detail"]

    # The job goes on without the client. Others are refused at once, and start no second one.
    deadline = time.monotonic() + 30
    while _query(client).json()["indexing"]["done"] < 4 and time.monotonic() < deadline:
        time.sleep(0.01)
    refused = _get(client, "/api/dashboard-widgets/runs/data")
    assert refused.status_code == 503 and 1 <= int(refused.headers["Retry-After"]) <= 15
    assert refused.json()["indexing"] == {"done": 4, "total": 5}
    runs = _get(client, "/api/filter/runs").json()  # a list has what is indexed, and says so
    assert runs["matched"] < 5 and runs["truncated"]
    assert "still being built" in runs["incomplete_reasons"][0]
    assert "of 5 runs" in runs["incomplete_reasons"][0]

    go_on.set()
    _wait_for_the_job()
    assert _count(_query(client)) == 5
    assert _get(client, "/api/filter/runs").json()["complete"] is True
    assert len(jobs) == 1


def test_a_query_whose_own_runs_are_indexed_is_answered_while_the_job_runs(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("a", "b", "c"):
        _run(home, name, days_ago=30)
    _run(home, "recent")
    (home / "runs" / "not-a-run").mkdir()
    client = _client(home)
    assert _count(_query(client, since="7d")) == 1
    monkeypatch.setattr(query_reads, "MAX_NEW_RUNS", 1)
    go_on = threading.Event()
    scan_capsule = cache.scan_capsule

    def held(capsule_dir: Path) -> Any:
        assert threading.current_thread().name != JOB or go_on.wait(30)
        return scan_capsule(capsule_dir)

    monkeypatch.setattr(cache, "scan_capsule", held)
    assert _query(client).status_code == 503
    assert _count(_query(client, since="7d")) == 1
    assert _query(client).status_code == 503  # still running
    go_on.set()
    _wait_for_the_job()
    assert _count(_query(client)) == 4


def test_a_list_that_is_cut_for_the_index_starts_the_job_too(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("a", "b", "c"):
        _run(home, name)
    monkeypatch.setattr(query_reads, "MAX_NEW_RUNS", 1)
    client = _client(home)
    values = _get(client, "/api/filter/suggest?dimension=model").json()
    assert (values["values"], values["truncated"]) == (["model-c"], True)
    _wait_for_the_job()
    assert _count(_query(client)) == 3


def test_the_job_ends_at_the_row_limit_and_the_query_is_then_refused(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("a", "b", "c", "d"):
        _run(home, name, calls=5)
    monkeypatch.setattr(query_reads, "MAX_NEW_RUNS", 1)
    monkeypatch.setattr(query_reads, "MAX_QUERY_ROWS", 12)
    client = _client(home)
    assert _query(client).status_code == 503
    _wait_for_the_job()
    over = _query(client)
    assert over.status_code == 422 and "`since`" in over.json()["detail"]


def test_an_index_that_cannot_be_saved_is_reported_and_not_retried_for_ever(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("a", "b", "c"):
        _run(home, name)
    monkeypatch.setattr(query_reads, "MAX_NEW_RUNS", 1)
    write_back = cache._write_back
    monkeypatch.setattr(cache, "_write_back", lambda *a, **k: False)
    client = _client(home)
    assert _query(client).status_code == 503
    _wait_for_the_job()
    stuck = _query(client)
    assert stuck.status_code == 503 and "Retry-After" not in stuck.headers
    assert "could not be saved" in stuck.json()["detail"]
    assert str(home) not in stuck.text
    # Once it can be saved, a later job repairs it.
    monkeypatch.setattr(cache, "_write_back", write_back)
    monkeypatch.setattr(query_reads, "UNSAVED_PAUSE_S", 0.0)
    assert _query(client).headers["Retry-After"] == "1"
    _wait_for_the_job()
    assert _count(_query(client)) == 3


def test_damaged_runs_do_not_keep_the_index_from_being_finished(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The bytes read of them count once, not again at every request."""
    for name in ("a", "b", "c"):
        (_run(home, name) / "model-calls.jsonl").write_text("{torn\n" * 500, encoding="utf-8")
    good = _run(home, "d")
    client = _client(home, max_diff_bytes=4_000)
    assert _query(client).status_code == 503
    _wait_for_the_job()
    answer = _query(client)
    assert _count(answer) == 1
    assert answer.json()["unusable_capsules"]["capsule_ids"] == ["a", "b", "c"]
    # One that was repaired is read again.
    (home / "runs" / "a" / "model-calls.jsonl").write_bytes(
        (good / "model-calls.jsonl").read_bytes()
    )
    assert _count(_query(client)) == 2


def test_a_cut_answer_says_why_and_what_to_do(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("a", "b", "c"):
        _run(home, name)
    client = _client(home)
    whole = _query(client, group_by=["model"], limit=3).json()
    assert whole["truncated"] is False and "truncated_reasons" not in whole
    cut = _query(client, group_by=["model"], limit=2).json()
    assert cut["truncated"] is True and "at most 2 rows" in cut["truncated_reasons"][0]
    monkeypatch.setattr("novafabric.serve.routers.query_panel.ROW_CAP", 1)
    capped = _query(client, group_by=["model"], limit=3).json()
    assert (len(capped["rows"]), capped["truncated"]) == (1, True)
    assert "at most 1 rows" in capped["truncated_reasons"][0]


def test_a_run_over_the_read_limits_is_left_out_and_named(home: Path) -> None:
    _run(home, "big", calls=100)
    _run(home, "small")
    for limits in ({"max_diff_bytes": 3_000}, {"max_diff_calls": 50}):
        answer = _query(_client(home, **limits))
        assert _count(answer) == 1
        assert answer.json()["unusable_capsules"] == {"total": 1, "capsule_ids": ["big"]}
    assert _count(_query(_client(home, loopback_bind=True))) == 2


def test_queries_are_read_one_at_a_time_and_off_the_event_loop(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _run(home, "a")
    threads: list[str] = []
    names = cache.CapsuleScan._names

    def noted(self: cache.CapsuleScan) -> tuple[list[str], list[str]]:
        threads.append(threading.current_thread().name)
        return names(self)

    monkeypatch.setattr(cache.CapsuleScan, "_names", noted)
    client = _client(home)
    _query(client)
    _get(client, "/api/filter/runs")
    _get(client, "/api/filter/suggest?dimension=model")
    _get(client, "/api/dashboard-widgets/runs/data")
    assert len(threads) == 4 and len(set(threads)) == 1 and threads[0].startswith("nova-query")
