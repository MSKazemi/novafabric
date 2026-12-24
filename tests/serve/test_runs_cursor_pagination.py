"""Cursor (keyset) pagination on /api/runs (v0.61 audit, Wave 2).

Offset pagination is O(offset) on a growing index; the search endpoint
already uses an opaque (created_at, run_id) cursor. /api/runs now accepts
the same `cursor` parameter (additive — offset behavior unchanged) and
returns `next_cursor` for stable, index-friendly paging.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from novafabric.registry.runs_cache import ensure_runs_cache, index_runs, upsert_run
from novafabric.registry.store import get_connection, init_schema
from novafabric.serve.app import create_app

TOKEN = "testtoken"
H = {"host": "127.0.0.1:4321"}


@pytest.fixture()
def client(tmp_path: Path) -> TestClient:
    base = tmp_path / "capsules"
    base.mkdir()
    db = tmp_path / "registry.db"
    conn = get_connection(db)
    init_schema(conn)
    ensure_runs_cache(conn)
    # 5 runs, two sharing one timestamp to exercise the (ts, id) tie-break.
    stamps = [
        ("r5", "2026-07-16T10:00:05Z"),
        ("r4", "2026-07-16T10:00:04Z"),
        ("r3b", "2026-07-16T10:00:03Z"),
        ("r3a", "2026-07-16T10:00:03Z"),
        ("r1", "2026-07-16T10:00:01Z"),
    ]
    for run_id, ts in stamps:
        upsert_run(
            conn,
            {"run_id": run_id, "status": "success", "created_at": ts, "command": []},
        )
    conn.commit()
    conn.close()
    app = create_app(token=TOKEN, capsule_dir=base, db_path=db, static_dir=None)
    return TestClient(app)


def _get(client: TestClient, **params: str | int) -> dict:
    r = client.get("/api/runs", params=params, headers={**H, "Authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 200
    return r.json()


def test_first_page_returns_next_cursor(client: TestClient) -> None:
    data = _get(client, limit=2)
    assert [r["run_id"] for r in data["runs"]] == ["r5", "r4"]
    assert data["next_cursor"]


def test_cursor_walks_all_pages_without_overlap_or_gap(client: TestClient) -> None:
    seen: list[str] = []
    cursor: str | None = None
    for _ in range(10):
        data = _get(client, limit=2, **({"cursor": cursor} if cursor else {}))
        seen.extend(r["run_id"] for r in data["runs"])
        cursor = data.get("next_cursor")
        if not cursor:
            break
    assert seen == ["r5", "r4", "r3b", "r3a", "r1"]


def test_tied_timestamps_break_on_run_id(client: TestClient) -> None:
    page1 = _get(client, limit=3)
    assert [r["run_id"] for r in page1["runs"]] == ["r5", "r4", "r3b"]
    page2 = _get(client, limit=3, cursor=page1["next_cursor"])
    assert [r["run_id"] for r in page2["runs"]] == ["r3a", "r1"]


def test_exhausted_cursor_returns_empty_and_no_next(client: TestClient) -> None:
    data = _get(client, limit=5)
    tail = _get(client, limit=5, cursor=data["next_cursor"])
    assert tail["runs"] == []
    assert tail.get("next_cursor") is None


def test_offset_mode_unchanged(client: TestClient) -> None:
    data = _get(client, limit=2, offset=2)
    assert [r["run_id"] for r in data["runs"]] == ["r3b", "r3a"]
    assert data["total"] == 5
    assert data["has_more"] is True


def test_invalid_cursor_falls_back_to_first_page(client: TestClient) -> None:
    data = _get(client, limit=2, cursor="not-a-cursor")
    assert [r["run_id"] for r in data["runs"]] == ["r5", "r4"]


# ---------- undated runs, and the capsule scan used when there is no index ----------

_NOON = "2026-07-16T12:00:00+00:00"
# (directory, run_id, created_at), newest first; runs without a timestamp come last.
_MIXED: list[tuple[str, str, str | None]] = [
    ("d1", "d1", "2026-07-17T12:00:00+00:00"),
    ("c", "c", _NOON),
    ("b", "b", _NOON),
    ("a", "a", _NOON),
    ("old", "old", "2026-07-15T12:00:00+00:00"),
    ("u4", "u4", ""),
    ("u3", "u3", None),
    ("u2", "u2", None),
    ("u1", "u1", None),
]
_ALL = [name for name, _, _ in _MIXED]
_PATHS = [("/api/runs", "runs"), ("/api/runs/search", "items")]


def _store(root: Path, rows: list[tuple[str, str, str | None]], *, indexed: bool) -> TestClient:
    base = root / "capsules"
    base.mkdir(parents=True)
    db = root / "registry.db"
    for name, run_id, created_at in rows:
        manifest = {"run_id": run_id, "status": "success", "command": [name]}
        if created_at is not None:
            manifest["created_at"] = created_at
        (base / name).mkdir()
        (base / name / "capsule.yaml").write_text(json.dumps(manifest), encoding="utf-8")
    if indexed:
        conn = get_connection(db)
        init_schema(conn)
        ensure_runs_cache(conn)
        for name, run_id, created_at in rows:
            upsert_run(
                conn,
                {
                    "run_id": run_id,
                    "status": "success",
                    "created_at": created_at,
                    "command": [name],
                    "capsule_path": str(base / name),
                },
            )
        conn.commit()
        conn.close()
    # No lifespan: without ``indexed`` the index stays empty and the scan answers.
    return TestClient(create_app(token=TOKEN, capsule_dir=base, db_path=db, static_dir=None))


def _page(client: TestClient, path: str, **params: str | int) -> dict:
    r = client.get(path, params=params, headers={**H, "Authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 200
    return r.json()


def _names(body: dict) -> list[str]:
    # The command names the directory, which tells apart two capsules of one run_id.
    return [r["command"][0] for r in body.get("runs", body.get("items"))]


def _walk(client: TestClient, path: str, limit: int) -> list[str]:
    seen: list[str] = []
    cursor: str | None = None
    for _ in range(20):
        body = _page(client, path, limit=limit, **({"cursor": cursor} if cursor else {}))
        seen.extend(_names(body))
        cursor = body["next_cursor"]
        if not cursor:
            return seen
    pytest.fail(f"cursor walk did not end: {seen}")


def _cursor(created_at: object, run_id: str) -> str:
    """A cursor as earlier releases encoded it."""
    payload = json.dumps({"ts": created_at, "id": run_id}, separators=(",", ":"))
    return base64.urlsafe_b64encode(payload.encode()).decode()


@pytest.mark.parametrize(("path", "field"), _PATHS)
@pytest.mark.parametrize("indexed", [True, False], ids=["index", "scan"])
def test_cursor_reaches_every_run_once(
    tmp_path: Path, indexed: bool, path: str, field: str
) -> None:
    client = _store(tmp_path, _MIXED, indexed=indexed)
    for limit in range(1, len(_MIXED) + 2):
        assert _walk(client, path, limit) == _ALL, limit


@pytest.mark.parametrize(("path", "field"), _PATHS)
def test_scan_pages_through_two_capsules_with_one_run_id(
    tmp_path: Path, path: str, field: str
) -> None:
    rows: list[tuple[str, str, str | None]] = [
        ("x", "x", _NOON),
        ("x-copy", "x", _NOON),
        ("y", "y", None),
        ("y-copy", "y", None),
    ]
    client = _store(tmp_path, rows, indexed=False)
    for limit in range(1, 5):
        assert _walk(client, path, limit) == ["x-copy", "x", "y-copy", "y"], limit


@pytest.mark.parametrize(("path", "field"), _PATHS)
def test_cursor_carries_between_the_scan_and_the_index(
    tmp_path: Path, path: str, field: str
) -> None:
    scan = _store(tmp_path / "scan", _MIXED, indexed=False)
    index = _store(tmp_path / "index", _MIXED, indexed=True)
    for first, second in ((scan, index), (index, scan)):
        for limit in range(1, len(_MIXED)):
            head = _page(first, path, limit=limit)
            tail = _page(second, path, limit=50, cursor=head["next_cursor"])
            assert _names(head) + _names(tail) == _ALL, limit


@pytest.mark.parametrize(("path", "field"), _PATHS)
def test_scan_still_reads_earlier_cursors(tmp_path: Path, path: str, field: str) -> None:
    client = _store(tmp_path, _MIXED, indexed=False)
    assert _names(_page(client, path, cursor=_cursor(_NOON, "b"))) == _ALL[3:]
    # An earlier scan wrote "" for a run with no created_at.
    assert _names(_page(client, path, cursor=_cursor("", "u3"))) == ["u2", "u1"]
    assert _names(_page(client, path, cursor=_cursor("", "u4"))) == ["u3", "u2", "u1"]


@pytest.mark.parametrize(("path", "field"), _PATHS)
def test_scan_takes_a_cursor_with_a_wrong_type_as_no_cursor(
    tmp_path: Path, path: str, field: str
) -> None:
    client = _store(tmp_path, _MIXED, indexed=False)
    assert _names(_page(client, path, cursor=_cursor(5, "x"))) == _ALL


def test_scan_offset_mode_and_cursor_precedence(tmp_path: Path) -> None:
    client = _store(tmp_path, _MIXED, indexed=False)
    first = _page(client, "/api/runs", limit=3, offset=3)
    assert _names(first) == _ALL[3:6]
    assert (first["total"], first["has_more"]) == (len(_ALL), True)
    # A cursor selects the page: offset is ignored, as on the index.
    last = _page(client, "/api/runs", limit=3, offset=99, cursor=first["next_cursor"])
    assert _names(last) == _ALL[6:]
    assert (last["has_more"], last["next_cursor"]) == (False, None)


# ---------- timestamps YAML does not read as text ----------


def test_yaml_timestamps_list_the_same_with_and_without_the_index(tmp_path: Path) -> None:
    # Unquoted, plain YAML reads these as datetime and date: not JSON, and not sortable
    # with the quoted one. A capsule manifest keeps each as the text written.
    values = {
        "quoted": '"2026-01-04T00:00:00+00:00"',
        "unquoted": "2026-01-03T23:00:00Z",
        "date": "2026-01-02",
    }
    base = tmp_path / "capsules"
    for name, value in values.items():
        (base / name).mkdir(parents=True)
        (base / name / "capsule.yaml").write_text(
            f"run_id: {name}\ncreated_at: {value}\nfinished_at: {value}\ncommand: [{name}]\n",
            encoding="utf-8",
        )
    db = tmp_path / "index.db"
    conn = get_connection(db)
    init_schema(conn)
    index_runs(base, conn)
    conn.commit()
    conn.close()
    scan, index = (
        TestClient(create_app(token=TOKEN, capsule_dir=base, db_path=path, static_dir=None))
        for path in (tmp_path / "empty.db", db)
    )

    want = ["2026-01-04T00:00:00+00:00", "2026-01-03T23:00:00Z", "2026-01-02"]
    for client in (scan, index):
        for path, field in _PATHS:
            assert [r["created_at"] for r in _page(client, path)[field]] == want
            assert _walk(client, path, 1) == list(values)
    head = _page(scan, "/api/runs", limit=1)
    assert _names(_page(index, "/api/runs", cursor=head["next_cursor"])) == ["unquoted", "date"]
    for route in ("stats", "reports/run-history", "reports/throughput", "reports/cost-burn"):
        _page(scan, f"/api/{route}")


@pytest.mark.parametrize(("path", "field"), _PATHS)
def test_scan_searches_a_numeric_run_id(tmp_path: Path, path: str, field: str) -> None:
    base = tmp_path / "capsules"
    (base / "seven").mkdir(parents=True)
    (base / "seven" / "capsule.yaml").write_text("run_id: 7\ncommand: [a]\n", encoding="utf-8")
    client = TestClient(
        create_app(token=TOKEN, capsule_dir=base, db_path=tmp_path / "r.db", static_dir=None)
    )

    assert [r["run_id"] for r in _page(client, path, q="7")[field]] == ["7"]
    assert _page(client, path, q="zzz")[field] == []


@pytest.mark.parametrize("value", ["[1, 2]", "{a: 1}"], ids=["list", "mapping"])
def test_scan_lists_a_created_at_that_is_no_time_as_undated(tmp_path: Path, value: str) -> None:
    base = tmp_path / "capsules"
    for name, created_at in (("odd", value), ("ok", f'"{_NOON}"')):
        (base / name).mkdir(parents=True)
        (base / name / "capsule.yaml").write_text(
            f"run_id: {name}\ncreated_at: {created_at}\ncommand: [{name}]\n", encoding="utf-8"
        )
    client = TestClient(
        create_app(token=TOKEN, capsule_dir=base, db_path=tmp_path / "r.db", static_dir=None)
    )

    for path, field in _PATHS:
        rows = _page(client, path, since="2026-01-01")[field]
        assert [r["run_id"] for r in rows] == ["ok"]
        assert [(r["run_id"], r["created_at"]) for r in _page(client, path)[field]] == [
            ("ok", _NOON),
            ("odd", None),
        ]
        assert _walk(client, path, 1) == ["ok", "odd"]
    for route in ("stats", "reports/run-history", "reports/throughput", "reports/cost-burn"):
        _page(client, f"/api/{route}")


def test_scan_searches_a_command_holding_a_number(tmp_path: Path) -> None:
    base = tmp_path / "capsules"
    (base / "n").mkdir(parents=True)
    (base / "n" / "capsule.yaml").write_text("run_id: n\ncommand: [a, 3]\n", encoding="utf-8")
    client = TestClient(
        create_app(token=TOKEN, capsule_dir=base, db_path=tmp_path / "r.db", static_dir=None)
    )

    for path, field in _PATHS:
        assert [r["command"] for r in _page(client, path, q="a 3")[field]] == [["a", "3"]]
    assert [r["run_id"] for r in _page(client, "/api/reports/run-history", agent="a")["rows"]] == [
        "n"
    ]
