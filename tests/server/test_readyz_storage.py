"""``/readyz`` says not ready when the store or the audit log cannot be written.

A container on a full volume answered 200 on every probe while each write failed. ``/livez``
stays a pure liveness answer: a restart frees no space.
"""

from __future__ import annotations

import inspect
import logging
import os
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from novafabric.serve.app import create_app as create_dashboard
from novafabric.server import observability
from novafabric.server.app import create_app as create_server
from novafabric.server.config import ServerConfig

LOCALHOST = {"host": "127.0.0.1:4321"}


def _app(kind: str, root: Path) -> FastAPI:
    if kind == "server":
        return create_server(ServerConfig(db_path=str(root / "registry.db"), insecure_no_auth=True))
    return create_dashboard(
        token="t" * 43, capsule_dir=root / "capsules", db_path=root / "registry.db"
    )


@pytest.fixture(params=["server", "dashboard"])
def probe(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[[str], Any]:
    """GET a probe path of each app, with its store and audit log under ``tmp_path``."""
    (tmp_path / "capsules").mkdir()
    (tmp_path / "audit").mkdir()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path))
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(tmp_path / "capsules"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit" / "audit.jsonl"))
    client = TestClient(_app(request.param, tmp_path), raise_server_exceptions=False)
    return lambda path: client.get(path, headers=LOCALHOST)


def _volume(monkeypatch: pytest.MonkeyPatch, **values: int) -> None:
    """Every volume reports *values*; unset ones describe a roomy filesystem."""
    room = 1 << 20
    fields = {"f_frsize": 4096, "f_blocks": room, "f_bfree": room, "f_bavail": room,
              "f_files": room, "f_ffree": room, "f_favail": room, **values}  # fmt: skip
    monkeypatch.setattr(observability.os, "statvfs", lambda _p: SimpleNamespace(**fields))


def test_a_volume_with_room_is_ready(
    probe: Callable[[str], Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _volume(monkeypatch)
    answer = probe("/readyz")
    assert answer.status_code == 200, answer.text
    assert answer.json()["checks"]["disk_space"] == "ok"
    assert answer.json()["checks"]["storage_writable"] == "ok"


@pytest.mark.parametrize(
    "full", [{"f_bavail": 3, "f_bfree": 3}, {"f_favail": 0, "f_ffree": 0}], ids=["bytes", "inodes"]
)
def test_a_full_volume_is_not_ready_and_still_alive(
    probe: Callable[[str], Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    full: dict[str, int],
) -> None:
    _volume(monkeypatch, **full)
    with caplog.at_level(logging.INFO):
        answers = [probe("/readyz") for _ in range(3)]
        assert [a.status_code for a in answers] == [503, 503, 503]
        assert answers[0].json()["checks"]["disk_space"] == "fail"
        assert str(tmp_path) not in answers[0].text  # the path is for the log only
        assert probe("/livez").status_code == 200
        _volume(monkeypatch)
        assert probe("/readyz").status_code == 200
    said = [r.getMessage() for r in caplog.records if "disk_space" in r.getMessage()]
    assert len(said) == 2  # once per change, not once per probe
    assert str(tmp_path) in said[0] and said[1] == "ready again: disk_space"


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root ignores the mode"
)
def test_an_audit_log_that_cannot_be_written_is_not_ready(
    probe: Callable[[str], Any], tmp_path: Path
) -> None:
    (tmp_path / "audit").chmod(0o555)
    try:
        answer = probe("/readyz")
        assert answer.status_code == 503
        assert answer.json()["checks"]["storage_writable"] == "fail"
        assert probe("/livez").status_code == 200
    finally:
        (tmp_path / "audit").chmod(0o755)
    assert probe("/readyz").status_code == 200


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root ignores the mode"
)
def test_a_dashboard_may_serve_a_store_it_only_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = tmp_path / "capsules"
    store.mkdir()
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    store.chmod(0o555)
    try:
        client = TestClient(_app("dashboard", tmp_path), raise_server_exceptions=False)
        assert client.get("/readyz", headers=LOCALHOST).status_code == 200
    finally:
        store.chmod(0o755)


def test_the_probe_writes_nothing(probe: Callable[[str], Any], tmp_path: Path) -> None:
    before = sorted(tmp_path.rglob("*"))
    probe("/readyz")
    assert sorted(tmp_path.rglob("*")) == before


def test_a_place_without_a_size_or_an_inode_count_is_not_full(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _volume(monkeypatch, f_blocks=0, f_bavail=0, f_bfree=0)  # a pipe
    assert observability._no_space_problem(tmp_path) is None
    _volume(monkeypatch, f_files=0, f_ffree=0, f_favail=0)  # btrfs
    assert observability._no_space_problem(tmp_path) is None


@pytest.mark.parametrize("kind", ["server", "dashboard"])
def test_a_slow_check_does_not_hold_up_livez(kind: str, tmp_path: Path) -> None:
    """On the event loop a hung volume or database would fail the liveness probe too."""
    endpoints = {
        getattr(r, "path", ""): getattr(r, "endpoint", None) for r in _app(kind, tmp_path).routes
    }
    assert not inspect.iscoroutinefunction(endpoints["/readyz"])
    assert inspect.iscoroutinefunction(endpoints["/livez"])
