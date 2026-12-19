"""The routes that scan every run's ``lineage.jsonl`` hold a bounded amount of it.

``GET /api/runs/{run_id}/run-lineage`` and ``/children`` read the file of every run, so
what one run holds reaches a request about another. A shared server reads it line by
line, leaves out a line over the limit and says how many it left out, and refuses an
answer whose edges are over a byte limit. A local server has no limit unless one is set.
"""

from __future__ import annotations

import json
import tracemalloc
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve import app as serve_app  # noqa: E402
from novafabric.serve import lineage_scan  # noqa: E402

TOKEN = "lineage-scan-token"
HEADERS = {"host": "127.0.0.1:4321", "authorization": f"Bearer {TOKEN}"}
ROUTES = ["run-lineage", "children"]


def _edge(child: str, **extra: Any) -> str:
    return json.dumps(
        {
            "source_run_id": "parent",
            "target_run_id": child,
            "parent_run_id": "parent",
            "edge_type": "spawned",
            **extra,
        }
    )


@pytest.fixture()
def runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    for name in list(__import__("os").environ):
        if name.startswith("NOVA_SERVE_MAX_DIFF_"):
            monkeypatch.delenv(name)
    base = tmp_path / "runs"
    for name in ("parent", "child-1", "child-2"):
        (base / name).mkdir(parents=True)
        (base / name / "capsule.yaml").write_text(f"run_id: {name}\nstatus: success\n")
    return base


def _write(runs: Path, run: str, *lines: str) -> None:
    (runs / run / "lineage.jsonl").write_text("".join(f"{line}\n" for line in lines))


def _client(runs: Path, *, shared: bool) -> TestClient:
    app = serve_app.create_app(
        token=TOKEN,
        capsule_dir=runs,
        db_path=runs.parent / "r.db",
        static_dir=None,
        loopback_bind=not shared,
    )
    return TestClient(app, raise_server_exceptions=False)


def _get(client: TestClient, route: str) -> Any:
    return client.get(f"/api/runs/parent/{route}", headers=HEADERS)


def _found(route: str, body: dict[str, Any]) -> list[str]:
    if route == "children":
        return sorted(child["run_id"] for child in body["children"])
    return sorted(edge["target_run_id"] for edge in body["edges"])


@pytest.mark.parametrize("route", ROUTES)
def test_a_line_over_the_limit_is_left_out_and_counted(runs: Path, route: str) -> None:
    long = _edge("child-1", note="x" * lineage_scan.MAX_LINEAGE_LINE_BYTES)
    _write(runs, "child-1", long, _edge("child-1"))
    _write(runs, "child-2", _edge("child-2"))
    body = _get(_client(runs, shared=True), route).json()
    assert _found(route, body) == ["child-1", "child-2"]  # the lines after it are read
    assert body["skipped_lines"] == 1
    if route == "run-lineage":
        assert all("note" not in edge for edge in body["edges"])


@pytest.mark.parametrize("length", [-1, 0, 1])
def test_the_line_limit_counts_the_line_without_its_end(runs: Path, length: int) -> None:
    empty = len(_edge("child-1", note="").encode())
    note = "x" * (lineage_scan.MAX_LINEAGE_LINE_BYTES - empty + length)
    (runs / "child-1" / "lineage.jsonl").write_text(_edge("child-1", note=note))  # no newline
    body = _get(_client(runs, shared=True), "run-lineage").json()
    assert (body["count"], body["skipped_lines"]) == ((1, 0) if length <= 0 else (0, 1))


def test_a_local_server_reads_the_long_line(runs: Path) -> None:
    long = _edge("child-1", note="x" * lineage_scan.MAX_LINEAGE_LINE_BYTES)
    _write(runs, "child-1", long)
    body = _get(_client(runs, shared=False), "run-lineage").json()
    assert (body["count"], body["skipped_lines"]) == (1, 0)


@pytest.mark.parametrize("route", ROUTES)
def test_lines_that_are_no_record_are_counted_not_an_error(runs: Path, route: str) -> None:
    _write(runs, "child-1", "not json", "[1, 2]", "[" * 100_000, "", _edge("child-1"))
    response = _get(_client(runs, shared=True), route)
    assert response.status_code == 200, response.text
    assert _found(route, response.json()) == ["child-1"]
    assert response.json()["skipped_lines"] == 3


@pytest.mark.parametrize("route", ROUTES)
def test_edges_over_the_answer_limit_are_refused_on_a_shared_server(
    runs: Path, route: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lineage_scan, "MAX_LINEAGE_ANSWER_BYTES", 200)
    _write(runs, "child-1", _edge("child-1"))
    _write(runs, "child-2", _edge("child-2"))
    response = _get(_client(runs, shared=True), route)
    assert response.status_code == 413, response.text
    detail = response.json()["detail"]
    assert "200 bytes" in detail and "nova run lineage parent" in detail
    assert _get(_client(runs, shared=False), route).status_code == 200


@pytest.mark.parametrize("route", ROUTES)
def test_one_large_line_in_another_run_is_not_loaded(runs: Path, route: str) -> None:
    """6 MB of empty objects on one line would take well over 100 MB once parsed."""
    _write(runs, "child-2", '{"a":[' + ",".join(["{}"] * 2_000_000) + "]}")
    _write(runs, "child-1", _edge("child-1"))
    client = _client(runs, shared=True)
    assert _get(client, route).status_code == 200  # warm up: imports are not counted
    tracemalloc.start()
    try:
        response = _get(client, route)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert _found(route, response.json()) == ["child-1"]
    assert peak < 20_000_000, peak
