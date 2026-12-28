"""ADR-0339 read limits on the audit coverage, report and bundle routes.

The tests count the bytes read from each file, not time or memory.
"""

from __future__ import annotations

import base64
import io
import json
import os
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from novafabric.compliance.audit.engine import _has_evidence  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "audit-limit-" + "token-0123456789abcdefABCDEF"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
EVENTS = "tool-permission-events.jsonl"
OUTPUT = "big.txt"
LIMIT = 100_000


class _Counted:
    def __init__(self, handle: Any, sizes: list[int]) -> None:
        self._handle, self._sizes = handle, sizes

    def _count(self, data: bytes) -> bytes:
        self._sizes.append(len(data))
        return data

    def read(self, *args: int) -> bytes:
        return self._count(self._handle.read(*args))

    def readline(self, *args: int) -> bytes:
        return self._count(self._handle.readline(*args))

    def __iter__(self) -> Iterator[bytes]:
        return iter(self.readline, b"")

    def __enter__(self) -> _Counted:
        return self

    def __exit__(self, *exc: object) -> None:
        self._handle.close()

    def __getattr__(self, attr: str) -> Any:
        return getattr(self._handle, attr)


@pytest.fixture
def reads(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[int]]:
    """The size of every read of the watched capsule files, by file name."""
    if not os.path.isdir("/proc/self/fd"):
        pytest.skip("needs /proc to name the file being read")
    seen: dict[str, list[int]] = {}
    fdopen = os.fdopen

    def counting(fd: int, *args: Any, **kwargs: Any) -> Any:
        name = os.path.basename(os.readlink(f"/proc/self/fd/{fd}"))
        handle = fdopen(fd, *args, **kwargs)
        if name not in (EVENTS, OUTPUT):
            return handle
        return _Counted(handle, seen.setdefault(name, []))

    monkeypatch.setattr(os, "fdopen", counting)
    return seen


def _run(tmp_path: Path, *, events: str, output: int = 10) -> Path:
    cdir = tmp_path / "runs" / "run-a"
    (cdir / "outputs").mkdir(parents=True)
    (cdir / "capsule.yaml").write_text("run_id: run-a\nexit_code: 0\n", encoding="utf-8")
    (cdir / "redaction-proof.json").write_text("{}")
    (cdir / EVENTS).write_text(events, encoding="utf-8")
    (cdir / "outputs" / OUTPUT).write_text("x" * output, encoding="utf-8")
    return cdir


def _event(pad: int = 0, **extra: str) -> str:
    return json.dumps({"decision": "allow", "pad": "x" * pad, **extra}) + "\n"


def _client(tmp_path: Path, **kwargs: Any) -> TestClient:
    app = create_app(
        token=TOKEN, capsule_dir=tmp_path / "runs", db_path=tmp_path / "registry.db", **kwargs
    )
    return TestClient(app, base_url="http://127.0.0.1")


def _limited(tmp_path: Path) -> TestClient:
    return _client(tmp_path, loopback_bind=True, max_diff_bytes=LIMIT)


def test_a_record_stream_is_read_a_line_at_a_time(
    tmp_path: Path, reads: dict[str, list[int]]
) -> None:
    cdir = _run(tmp_path, events=_event(1_000) * 500 + _event(decision="deny"))
    assert _has_evidence(cdir, "policy_events") is True
    assert 0 < max(reads[EVENTS]) < 2_000


def test_a_line_separator_inside_a_string_does_not_split_a_record(tmp_path: Path) -> None:
    record = json.dumps({"decision": "deny", "note": "a\u2028b"}, ensure_ascii=False)
    cdir = _run(tmp_path, events=record + "\n")
    assert _has_evidence(cdir, "policy_events") is True


@pytest.mark.parametrize("route", ["coverage", "report", "bundle"])
def test_a_record_over_the_byte_limit_is_refused(
    tmp_path: Path, reads: dict[str, list[int]], route: str
) -> None:
    _run(tmp_path, events=_event(3 * LIMIT))
    url = f"/api/compliance/audit/{route}"
    with _limited(tmp_path) as client:
        reads.clear()
        if route == "coverage":
            response = client.get(url, headers=AUTH)
        else:
            response = client.post(url, headers=AUTH, json={"run_id": "run-a"})
    assert response.status_code == 413, response.text
    assert EVENTS in response.json()["detail"]
    assert "--max-diff-bytes" in response.json()["detail"]
    assert max(reads[EVENTS]) <= LIMIT + 1


def test_evidence_bind_refuses_a_record_over_the_byte_limit(tmp_path: Path) -> None:
    cdir = _run(tmp_path, events=_event())
    call = json.dumps({"status": "error", "pad": "x" * 3 * LIMIT}) + "\n"
    (cdir / "model-calls.jsonl").write_text(call, encoding="utf-8")
    with _limited(tmp_path) as client:
        response = client.post(
            "/api/evidence/run-a/bind",
            headers=AUTH,
            json={"profile": "nist-ai-rmf", "confirmed": True},
        )
    assert response.status_code == 413, response.text
    assert "model-calls.jsonl" in response.json()["detail"]
    assert "--max-diff-bytes" in response.json()["detail"]


def test_local_server_audits_a_large_record(tmp_path: Path) -> None:
    _run(tmp_path, events=_event(3 * LIMIT))
    with _client(tmp_path, loopback_bind=True) as client:
        assert client.get("/api/compliance/audit/coverage", headers=AUTH).status_code == 200


def test_bundle_over_the_byte_limit_is_refused_before_the_files_are_read(
    tmp_path: Path, reads: dict[str, list[int]]
) -> None:
    _run(tmp_path, events=_event(decision="deny"), output=2 * LIMIT)
    with _limited(tmp_path) as client:
        reads.clear()
        response = client.post("/api/compliance/audit/bundle", headers=AUTH, json={})
    assert response.status_code == 413, response.text
    assert "--max-diff-bytes" in response.json()["detail"]
    assert "nova audit bundle" in response.json()["detail"]
    assert sum(reads.get(OUTPUT, [])) == 0


def test_bundle_within_the_limit_carries_the_files(tmp_path: Path) -> None:
    _run(tmp_path, events=_event(decision="deny"))
    with _limited(tmp_path) as client:
        response = client.post("/api/compliance/audit/bundle", headers=AUTH, json={})
    assert response.status_code == 200, response.text
    raw = base64.b64decode(response.json()["content_base64"])
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        assert "capsules/run-a/outputs/big.txt" in zf.namelist()


def test_a_limit_other_than_bytes_does_not_hide_evidence(tmp_path: Path) -> None:
    """An unset byte limit is no limit, not ``sys.maxsize`` given to a read."""
    _run(tmp_path, events=_event(decision="deny"))

    def scores(client: TestClient) -> dict[str, Any]:
        response = client.get("/api/compliance/audit/coverage", headers=AUTH)
        assert response.status_code == 200, response.text
        body: dict[str, Any] = response.json()
        body.pop("report_id", None)
        body.pop("generated_at", None)
        return body

    with _client(tmp_path, loopback_bind=True) as client:
        unlimited = scores(client)
    with _client(tmp_path, loopback_bind=True, max_diff_calls=1000) as client:
        assert scores(client) == unlimited
        bundle = client.post("/api/compliance/audit/bundle", headers=AUTH, json={})
    assert bundle.status_code == 200, bundle.text
