"""Run-list command search, totals across pages, date bounds without an index, cut searches."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from novafabric.query.content_index import fts5_available, maybe_index_capsule
from novafabric.registry.runs_cache import ensure_runs_cache, query_runs, upsert_run
from novafabric.registry.store import get_connection, init_schema
from novafabric.serve.app import create_app

TOKEN = "testtoken"
H = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}

_COMMANDS = {
    "r0": ["python", "train.py"],
    "r1": ["python", "Évaluer.py"],
    "r2": ["echo", 'say "hi"'],
    "r3": ["runx1"],
}


def _index(db: Path) -> None:
    conn = get_connection(db)
    init_schema(conn)
    ensure_runs_cache(conn)
    for i, (run_id, command) in enumerate(_COMMANDS.items()):
        upsert_run(
            conn,
            {
                "run_id": run_id,
                "created_at": f"2026-01-0{i + 1}T10:00:00+00:00",
                "command": command,
            },
        )
    conn.commit()
    conn.close()


def _client(capsules: Path, db: Path) -> TestClient:
    return TestClient(create_app(token=TOKEN, capsule_dir=capsules, db_path=db, static_dir=None))


@pytest.mark.parametrize(
    ("needle", "expected"),
    [
        ("python train.py", ["r0"]),
        ("évaluer", ["r1"]),
        ('"hi"', ["r2"]),
        ("R3", ["r3"]),
        ("run_1", []),  # "_" is not a wildcard
        ("%", []),  # nor is "%"
        ('", "', []),  # the stored JSON punctuation is not part of the command
    ],
)
def test_command_search_is_a_literal_substring(
    tmp_path: Path, needle: str, expected: list[str]
) -> None:
    _index(tmp_path / "registry.db")
    conn = get_connection(tmp_path / "registry.db")
    try:
        rows, total = query_runs(conn, q=needle)
    finally:
        conn.close()
    assert [r["run_id"] for r in rows] == expected
    assert total == len(expected)


def test_agent_filter_matches_the_command_only(tmp_path: Path) -> None:
    _index(tmp_path / "registry.db")
    conn = get_connection(tmp_path / "registry.db")
    try:
        assert query_runs(conn, agent="python train")[1] == 1
        assert query_runs(conn, agent="r0")[1] == 0
    finally:
        conn.close()


def test_total_is_the_same_on_every_cursor_page(tmp_path: Path) -> None:
    capsules = tmp_path / "capsules"
    capsules.mkdir()
    _index(tmp_path / "registry.db")
    client = _client(capsules, tmp_path / "registry.db")
    for path, field in (("/api/runs", "total"), ("/api/runs/search", "total_approx")):
        first = client.get(path, params={"limit": 3}, headers=H).json()
        second = client.get(
            path, params={"limit": 3, "cursor": first["next_cursor"]}, headers=H
        ).json()
        assert (first[field], second[field]) == (4, 4)


def test_date_bounds_without_an_index(tmp_path: Path) -> None:
    capsules = tmp_path / "capsules"
    (capsules / "run-a").mkdir(parents=True)
    (capsules / "run-a" / "capsule.yaml").write_text(
        yaml.safe_dump(
            {"run_id": "run-a", "created_at": "2026-07-05T12:00:00+00:00", "command": ["x"]}
        )
    )
    client = _client(capsules, tmp_path / "registry.db")

    def ids(**params: str) -> list[str]:
        # Empty the index before each read, so the capsule-scan path answers.
        conn = get_connection(tmp_path / "registry.db")
        init_schema(conn)
        ensure_runs_cache(conn)
        conn.execute("DELETE FROM runs_cache")
        conn.commit()
        conn.close()
        body = client.get("/api/runs", params=params, headers=H).json()
        return [r["run_id"] for r in body["runs"]]

    assert ids(until="2026-07-05") == ["run-a"]
    assert ids(until="2026-07-05T13:00:00+02:00") == []  # 11:00 UTC
    assert ids(since="2026-07-05T13:00:00+02:00") == ["run-a"]


@pytest.mark.skipif(not fts5_available(), reason="sqlite build lacks FTS5")
def test_a_cut_content_search_is_reported(tmp_path: Path) -> None:
    capsules = tmp_path / "capsules"
    db = tmp_path / "registry.db"
    conn = get_connection(db)
    init_schema(conn)
    ensure_runs_cache(conn)
    for run_id in ("run-a", "run-b"):
        cap = capsules / run_id
        cap.mkdir(parents=True)
        (cap / "capsule.yaml").write_text(yaml.safe_dump({"run_id": run_id}))
        (cap / "model-calls.jsonl").write_text(
            json.dumps({"gen_ai.request.messages": [{"role": "user", "content": "an invoice"}]})
            + "\n"
        )
        maybe_index_capsule(conn, cap, run_id)
    conn.commit()
    conn.close()
    client = _client(capsules, db)

    for limit, shown, truncated in ((1, 1, True), (2, 2, False)):
        body = client.get(
            "/api/runs/search",
            params={"q": "invoice", "scope": "content", "limit": limit},
            headers=H,
        ).json()
        assert (len(body["items"]), body["truncated"]) == (shown, truncated)
