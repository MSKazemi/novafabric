"""The query index behind the dashboard: one request scans a bounded part of the store.

An aggregate over more than that is refused (a total over some of the runs is not a
total); a list of runs or values is cut and says so.
"""

from __future__ import annotations

import json
import os
import threading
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


def test_runs_written_before_the_window_do_not_count(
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


def test_a_new_store_is_indexed_over_several_requests(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("a", "b", "c", "d", "e"):
        _run(home, name)
    monkeypatch.setattr(query_reads, "MAX_NEW_RUNS", 2)
    client = _client(home)
    first = _query(client)
    assert (first.status_code, first.headers["Retry-After"]) == (503, "1")
    assert "ask again" in first.json()["detail"]
    runs = _get(client, "/api/filter/runs").json()  # two more, and those of before
    assert runs["matched"] == 4 and runs["truncated"]
    assert "still being built" in runs["incomplete_reasons"][0]
    assert _count(_query(client)) == 5


def test_damaged_runs_do_not_keep_the_index_from_being_finished(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The bytes read of them count once, not again at every request."""
    for name in ("a", "b", "c"):
        (_run(home, name) / "model-calls.jsonl").write_text("{torn\n" * 500, encoding="utf-8")
    good = _run(home, "d")
    client = _client(home, max_diff_bytes=4_000)
    answers = [_query(client) for _ in range(5)]
    assert answers[0].status_code == 503
    assert _count(answers[-1]) == 1
    assert answers[-1].json()["unusable_capsules"]["capsule_ids"] == ["a", "b", "c"]
    # One that was repaired is read again.
    (home / "runs" / "a" / "model-calls.jsonl").write_bytes(
        (good / "model-calls.jsonl").read_bytes()
    )
    assert _count(_query(client)) == 2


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
