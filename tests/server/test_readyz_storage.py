"""``/readyz`` says degraded when the store or the audit log cannot be written.

A container on a full volume answered ``ok`` on every probe while each write failed. The
status stays 200: a 503 would take the reads away too, with the only replica of a chart.
Only a database or schema failure gives 503. ``/livez`` stays a pure liveness answer.
"""

from __future__ import annotations

import errno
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
def test_a_full_volume_is_degraded_and_still_serves(
    probe: Callable[[str], Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    full: dict[str, int],
) -> None:
    _volume(monkeypatch, **full)
    with caplog.at_level(logging.INFO):
        answers = [probe("/readyz") for _ in range(3)]
        assert [a.status_code for a in answers] == [200, 200, 200]
        assert answers[0].json()["status"] == "degraded"
        assert answers[0].json()["checks"]["disk_space"] == "degraded"
        assert str(tmp_path) not in answers[0].text  # the path is for the log only
        assert probe("/livez").status_code == 200
        _volume(monkeypatch)
        assert probe("/readyz").json()["status"] == "ok"
    said = [r.getMessage() for r in caplog.records if "disk_space" in r.getMessage()]
    assert len(said) == 2  # once per change, not once per probe
    assert str(tmp_path) in said[0] and said[1] == "storage recovered: disk_space"


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root ignores the mode"
)
def test_an_audit_log_that_cannot_be_written_is_degraded(
    probe: Callable[[str], Any], tmp_path: Path
) -> None:
    (tmp_path / "audit").chmod(0o555)
    try:
        answer = probe("/readyz")
        assert (answer.status_code, answer.json()["status"]) == (200, "degraded")
        assert answer.json()["checks"]["storage_writable"] == "degraded"
        assert probe("/livez").status_code == 200
    finally:
        (tmp_path / "audit").chmod(0o755)
    assert probe("/readyz").json()["status"] == "ok"


def test_a_volume_that_does_not_answer_is_degraded(
    probe: Callable[[str], Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def gone(_path: object) -> None:
        raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(observability.os, "statvfs", gone)
    answer = probe("/readyz")
    assert (answer.status_code, answer.json()["checks"]["disk_space"]) == (200, "degraded")


def test_a_database_failure_is_a_503_whatever_the_volume_says() -> None:
    checks = {"db": lambda: "fail", "disk_space": lambda: "degraded"}
    assert observability.readiness_response(checks).status_code == 503


def test_a_degraded_check_is_zero_in_the_gauge() -> None:
    seen: dict[str, bool] = {}
    gauge = SimpleNamespace(set_readyz_check=seen.__setitem__)
    checks = {"db": lambda: "ok", "disk_space": lambda: "degraded"}
    observability.readiness_response(checks, metrics=gauge)  # type: ignore[arg-type]
    assert seen == {"db": True, "disk_space": False}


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
        assert client.get("/readyz", headers=LOCALHOST).json()["status"] == "ok"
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


def test_with_postgres_the_volume_of_the_registry_file_still_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The API keys, SCIM users and workspaces are in ``registry.db`` with it too."""
    (tmp_path / "registry").mkdir()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(observability, "check_postgres_db", lambda _dsn: "ok")
    monkeypatch.setattr(observability, "check_migrations_postgres", lambda _dsn: "ok")
    config = ServerConfig(
        db_path=str(tmp_path / "registry" / "registry.db"),
        backend="postgres",
        postgres_dsn="postgresql://127.0.0.1:1/none",
        insecure_no_auth=True,
    )
    client = TestClient(create_server(config), raise_server_exceptions=False)
    assert client.get("/readyz").json()["checks"]["disk_space"] == "ok"
    room = observability._no_space_problem
    monkeypatch.setattr(
        observability,
        "_no_space_problem",
        lambda path: "full" if Path(path) == tmp_path / "registry" else room(path),
    )
    answer = client.get("/readyz")
    assert (answer.status_code, answer.json()["checks"]["disk_space"]) == (200, "degraded")
