"""ADR-0339 read limits on the routes that read a proof or a call file whole.

The tests count the bytes read from the file, not time or memory.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve.app import _evidence_facts, create_app  # noqa: E402
from novafabric.serve.diff_limits import DEFAULT_MAX_DIFF_BYTES  # noqa: E402

TOKEN = "bounded-read-token-0123456789abcdefABCDEF"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
PROOF = "redaction-proof.json"
CALLS = "model-calls.jsonl"
LIMIT = 10_000


class _Counted:
    def __init__(self, handle: Any, name: str, read: dict[str, int]) -> None:
        self._handle, self._name, self._read = handle, name, read

    def _count(self, data: bytes) -> bytes:
        self._read[self._name] = self._read.get(self._name, 0) + len(data)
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
def bytes_read(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, int]]:
    """Bytes read from each capsule file, by file name."""
    read: dict[str, int] = {}
    fdopen = os.fdopen

    def counting(fd: int, *args: Any, **kwargs: Any) -> Any:
        name = os.path.basename(os.readlink(f"/proc/self/fd/{fd}"))
        handle = fdopen(fd, *args, **kwargs)
        return _Counted(handle, name, read) if name in (PROOF, CALLS) else handle

    if not os.path.isdir("/proc/self/fd"):
        pytest.skip("needs /proc to name the file being read")
    monkeypatch.setattr(os, "fdopen", counting)
    yield read


def _call(pad: int = 0) -> str:
    return json.dumps(
        {
            "gen_ai.request.model": "gpt-4o-mini",
            "gen_ai.usage.input_tokens": 3,
            "gen_ai.usage.output_tokens": 4,
            "started_at": datetime.now(tz=timezone.utc).isoformat(),
            "pad": "x" * pad,
        }
    )


def _run(tmp_path: Path, *, proof_pad: int = 0, call_pad: int = 0) -> Path:
    cdir = tmp_path / "runs" / "run-a"
    cdir.mkdir(parents=True)
    (cdir / "capsule.yaml").write_text("run_id: run-a\nexit_code: 0\n", encoding="utf-8")
    proof = {"findings": [], "findings_count": {"total": 0}, "pad": "x" * proof_pad}
    (cdir / PROOF).write_text(json.dumps(proof, indent=2), encoding="utf-8")
    (cdir / CALLS).write_text(_call(call_pad) + "\n", encoding="utf-8")
    return cdir


def _client(tmp_path: Path, **kwargs: Any) -> TestClient:
    app = create_app(
        token=TOKEN, capsule_dir=tmp_path / "runs", db_path=tmp_path / "registry.db", **kwargs
    )
    return TestClient(app, base_url="http://127.0.0.1")


PROOF_ROUTES = ["/api/runs/run-a/redaction-proof", "/api/runs/run-a/scan-secrets"]


@pytest.mark.parametrize("route", PROOF_ROUTES)
def test_proof_over_the_byte_limit_is_refused_unread(
    tmp_path: Path, bytes_read: dict[str, int], route: str
) -> None:
    _run(tmp_path, proof_pad=100_000)
    with _client(tmp_path, loopback_bind=True, max_diff_bytes=LIMIT) as client:
        response = client.get(route, headers=AUTH)
    assert response.status_code == 413, response.text
    assert "--max-diff-bytes" in response.json()["detail"]
    assert PROOF in response.json()["detail"]
    assert bytes_read.get(PROOF, 0) == 0


@pytest.mark.parametrize("route", PROOF_ROUTES)
def test_shared_server_limits_the_proof_by_default(
    tmp_path: Path, bytes_read: dict[str, int], route: str
) -> None:
    _run(tmp_path, proof_pad=DEFAULT_MAX_DIFF_BYTES)
    with _client(tmp_path) as client:
        assert client.get(route, headers=AUTH).status_code == 413
    assert bytes_read.get(PROOF, 0) == 0


def test_proof_over_the_value_limit_is_refused(tmp_path: Path) -> None:
    cdir = _run(tmp_path)
    (cdir / PROOF).write_text(json.dumps({"findings": [], "pad": [{}] * 100}), "utf-8")
    with _client(tmp_path, loopback_bind=True, max_diff_values=50) as client:
        response = client.get(PROOF_ROUTES[0], headers=AUTH)
    assert response.status_code == 413
    assert "--max-diff-values" in response.json()["detail"]


@pytest.mark.parametrize("route", PROOF_ROUTES)
def test_local_server_reads_a_large_proof(tmp_path: Path, route: str) -> None:
    _run(tmp_path, proof_pad=100_000)
    with _client(tmp_path, loopback_bind=True) as client:
        assert client.get(route, headers=AUTH).status_code == 200


def test_evidence_facts_call_an_oversize_proof_unusable_without_reading_it(
    tmp_path: Path, bytes_read: dict[str, int]
) -> None:
    cdir = _run(tmp_path, proof_pad=100_000)
    facts = _evidence_facts(cdir, (100, LIMIT, 1000, 100, 1000))["redaction_proof"]
    assert facts["present"] is True
    assert facts["usable"] is False
    assert facts["sha256"] is None
    assert bytes_read.get(PROOF, 0) == 0


def test_cost_report_refuses_a_call_file_over_the_limit_unread(
    tmp_path: Path, bytes_read: dict[str, int]
) -> None:
    _run(tmp_path, call_pad=100_000)
    with _client(tmp_path, loopback_bind=True, max_diff_bytes=LIMIT) as client:
        bytes_read.clear()  # the startup ingest is not the request
        body = client.get("/api/cost/report", headers=AUTH).json()
    assert body["totals"] is None
    assert "--max-diff-bytes" in body["aggregate"]["reason"]
    assert bytes_read.get(CALLS, 0) == 0


def test_cost_report_within_the_limit_is_unchanged(tmp_path: Path) -> None:
    _run(tmp_path)
    with _client(tmp_path, loopback_bind=True, max_diff_bytes=LIMIT) as client:
        body = client.get("/api/cost/report", headers=AUTH).json()
    assert body["by_model"][0]["calls"] == 1


def test_topology_seed_leaves_out_the_calls_of_an_oversize_run_unread(
    tmp_path: Path, bytes_read: dict[str, int]
) -> None:
    _run(tmp_path, call_pad=100_000)
    with _client(
        tmp_path, loopback_bind=True, max_diff_bytes=LIMIT, topology_enabled=True
    ) as client:
        bytes_read.clear()  # only the request is measured
        body = client.post("/api/topology/seed", headers=AUTH).json()
    assert body["edges_added"] == 0
    assert any("run-a" in e and "--max-diff-bytes" in e for e in body["errors"]), body
    assert bytes_read.get(CALLS, 0) == 0
