"""``POST /api/compliance/euaiact/export`` does not hold a run's files whole (ADR-0339).

The tests count the bytes one read returns, not time or memory.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "euaiact-bound-token-0123456789abcdefABCDEF"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
ROUTE = "/api/compliance/euaiact/export"
LIMIT = 10_000
CHUNK = 1 << 20
BIG = 3 * CHUNK
WATCHED = ("capsule.yaml", "model-calls.jsonl", "tool-calls.jsonl", "evidence.json")


def _reading_for_the_export() -> bool:
    """Not the server's own indexing threads, which read under their own limits."""
    frame = sys._getframe()
    while frame is not None:
        if frame.f_code.co_filename.endswith("compliance/euaiact.py"):
            return True
        frame = frame.f_back  # type: ignore[assignment]
    return False


class _Counted:
    def __init__(self, handle: Any, name: str, largest: dict[str, int]) -> None:
        self._handle, self._name, self._largest = handle, name, largest

    def _count(self, data: bytes) -> bytes:
        if _reading_for_the_export():
            self._largest[self._name] = max(self._largest.get(self._name, 0), len(data))
        return data

    def read(self, *args: int) -> bytes:
        return self._count(self._handle.read(*args))

    def readline(self, *args: int) -> bytes:
        return self._count(self._handle.readline(*args))

    def __enter__(self) -> _Counted:
        return self

    def __exit__(self, *exc: object) -> None:
        self._handle.close()

    def __getattr__(self, attr: str) -> Any:
        return getattr(self._handle, attr)


@pytest.fixture
def largest_read(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, int]]:
    """The most bytes one read of each capsule file returned, by file name."""
    largest: dict[str, int] = {}
    fdopen = os.fdopen

    def counting(fd: int, *args: Any, **kwargs: Any) -> Any:
        name = os.path.basename(os.readlink(f"/proc/self/fd/{fd}"))
        handle = fdopen(fd, *args, **kwargs)
        return _Counted(handle, name, largest) if name in WATCHED else handle

    if not os.path.isdir("/proc/self/fd"):
        pytest.skip("needs /proc to name the file being read")
    monkeypatch.setattr(os, "fdopen", counting)
    yield largest


def _run(tmp_path: Path, files: dict[str, str], *, manifest_pad: int = 0) -> None:
    cdir = tmp_path / "runs" / "run-a"
    cdir.mkdir(parents=True)
    (cdir / "capsule.yaml").write_text(
        f"run_id: run-a\ncreated_at: '2026-01-02T00:00:00Z'\npad: {'x' * manifest_pad}\n",
        encoding="utf-8",
    )
    for name, text in files.items():
        (cdir / name).write_text(text, encoding="utf-8")


def _export(tmp_path: Path, **kwargs: Any) -> dict[str, Any]:
    app = create_app(
        token=TOKEN, capsule_dir=tmp_path / "runs", db_path=tmp_path / "registry.db", **kwargs
    )
    with TestClient(app, base_url="http://127.0.0.1") as client:
        response = client.post(ROUTE, headers=AUTH, json={})
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def _bounded(tmp_path: Path) -> dict[str, Any]:
    return _export(tmp_path, loopback_bind=True, max_diff_bytes=LIMIT)


def _tool(name: str, pad: int = 0) -> str:
    return json.dumps({"tool_name": name, "pad": "x" * pad}) + "\n"


def _approval(pad: int = 0) -> str:
    return (
        json.dumps({"approver_id": "alice", "action": "approved", "pad": "x" * pad}) + "\n"
    )


def test_large_record_files_are_read_in_pieces_and_answered_completely(
    tmp_path: Path, largest_read: dict[str, int]
) -> None:
    calls = json.dumps({"pad": "x" * 1000}) + "\n"
    tools = _tool("search", 1000) * (BIG // 1000) + _tool("human_approval")
    _run(
        tmp_path,
        {
            "model-calls.jsonl": calls * (BIG // 1000),
            "tool-calls.jsonl": tools,
            "human_approvals.jsonl": _approval(),
        },
    )
    body = _bounded(tmp_path)
    [record] = body["records"]
    assert {"output_record", "human_review_event"} <= set(record["logging_event_type"])
    assert "not_examined" not in record
    assert "incomplete_records" not in body
    assert largest_read["model-calls.jsonl"] <= CHUNK
    assert largest_read["tool-calls.jsonl"] <= LIMIT + 1


def test_a_tool_call_line_over_the_limit_is_said_not_examined(
    tmp_path: Path, largest_read: dict[str, int]
) -> None:
    _run(tmp_path, {"tool-calls.jsonl": _tool("human_review", 100_000) + _tool("search")})
    body = _bounded(tmp_path)
    [record] = body["records"]
    assert "unverified_event_types" not in record
    assert "tool-calls.jsonl" in record["not_examined"][0]
    assert "--max-diff-bytes" in record["not_examined"][0]
    assert body["incomplete_records"] == 1
    assert largest_read["tool-calls.jsonl"] <= LIMIT + 1


def test_a_review_found_after_an_oversize_line_needs_no_warning(tmp_path: Path) -> None:
    approvals = _approval(100_000) + _approval()
    _run(tmp_path, {"human_approvals.jsonl": approvals})
    body = _bounded(tmp_path)
    [record] = body["records"]
    assert "human_review_event" in record["logging_event_type"]
    assert "not_examined" not in record


def test_an_evidence_file_over_the_limit_is_said_not_examined(
    tmp_path: Path, largest_read: dict[str, int]
) -> None:
    _run(tmp_path, {"evidence.json": json.dumps({"input_classification": "x" * 100_000})})
    body = _bounded(tmp_path)
    [record] = body["records"]
    assert "input_classification" not in record["logging_event_type"]
    assert "evidence.json" in record["not_examined"][0]
    assert body["incomplete_records"] == 1
    assert largest_read.get("evidence.json", 0) == 0


def test_a_manifest_over_the_limit_is_listed_and_not_read(
    tmp_path: Path, largest_read: dict[str, int]
) -> None:
    _run(tmp_path, {}, manifest_pad=50_000)
    body = _export(tmp_path, loopback_bind=True, max_diff_manifest_bytes=LIMIT)
    [record] = body["records"]
    assert record["run_id"] == "run-a"
    assert "--max-diff-manifest-bytes" in record["manifest_error"]
    assert "logging_event_type" not in record
    assert body["incomplete_records"] == 1
    assert largest_read.get("capsule.yaml", 0) <= LIMIT + 1


def test_a_local_server_with_no_limit_examines_everything(tmp_path: Path) -> None:
    _run(tmp_path, {"human_approvals.jsonl": _approval(100_000)})
    body = _export(tmp_path, loopback_bind=True)
    [record] = body["records"]
    assert "human_review_event" in record["logging_event_type"]
    assert "not_examined" not in record
    assert "incomplete_records" not in body
