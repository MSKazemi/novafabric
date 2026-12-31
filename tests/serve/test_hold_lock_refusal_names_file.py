"""A hold lock that cannot be taken: the HTTP answer names the file and the remedy.

The file is written relative to the data folder, so no server path leaves the server.
"""

from __future__ import annotations

import errno
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from novafabric.retention.holds import HoldLockError
from novafabric.serve.app import create_app
from novafabric.serve.refusal_text import hold_lock_refusal
from novafabric.server.capsule_delete import DeleteFailedError
from novafabric.server.errors import StorageWriteError

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="no hold locks without fcntl")

TOKEN = "hold-lock-token-12345"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
#: The remedy for a path that is in the way of a lock file (errno EISDIR here).
REMEDY = "check what is at that path"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home" / ".novafabric"
    home.mkdir(parents=True)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(home / "dashboard-audit.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "chain" / "audit.jsonl"))
    monkeypatch.chdir(tmp_path)
    return home


@pytest.fixture
def client(home: Path, tmp_path: Path) -> Iterator[TestClient]:
    capsules = tmp_path / "runs"
    capsules.mkdir()
    from _promote_capsule import make_capsule

    make_capsule("run-001", capsules)
    app = create_app(token=TOKEN, capsule_dir=capsules, static_mounted_by_caller=True)
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


def _block(path: Path) -> None:
    """Put a directory where the lock file belongs: it cannot be opened, by root either."""
    path.unlink(missing_ok=True)
    path.mkdir(parents=True)


def _place(client: TestClient) -> Any:
    return client.post("/api/holds", headers=HEADERS, json={"registry": "r", "reason": "exam"})


def _assert_names(answer: Any, name: str, tmp_path: Path) -> None:
    detail = answer.json()["detail"]
    assert name in detail, detail
    assert REMEDY in detail, detail
    assert str(tmp_path) not in detail, detail


def test_placing_a_hold(client: TestClient, home: Path, tmp_path: Path) -> None:
    _block(home / "registries" / "r" / ".holds.lock")

    answer = _place(client)

    assert answer.status_code == 503
    assert "no hold was placed" in answer.json()["detail"]
    _assert_names(answer, "registries/r/.holds.lock", tmp_path)


def test_releasing_a_hold(client: TestClient, home: Path, tmp_path: Path) -> None:
    hold_id = _place(client).json()["hold_id"]
    _block(home / "registries" / "r" / ".holds.lock")

    answer = client.post(f"/api/holds/{hold_id}/release", headers=HEADERS)

    assert answer.status_code == 503
    assert "the release did not finish" in answer.json()["detail"]
    _assert_names(answer, "registries/r/.holds.lock", tmp_path)


def test_deleting_a_run(client: TestClient, home: Path, tmp_path: Path) -> None:
    _block(home / "registries" / ".delete.lock")

    answer = client.delete("/api/runs/run-001", headers=HEADERS)

    assert answer.status_code == 503, answer.text
    assert "Nothing was deleted" in answer.json()["detail"]
    _assert_names(answer, "registries/.delete.lock", tmp_path)
    assert (tmp_path / "runs" / "run-001").is_dir()


def test_redacting_a_run(client: TestClient, home: Path, tmp_path: Path) -> None:
    _block(home / "registries" / ".delete.lock")

    answer = client.post("/api/runs/run-001/redact", headers=HEADERS, json={"confirmed": True})

    assert "Change blocked" in answer.text, answer.text
    _assert_names(answer, "registries/.delete.lock", tmp_path)


def test_a_file_outside_the_data_folder_is_named_alone(home: Path, tmp_path: Path) -> None:
    other = tmp_path / "elsewhere" / "registries" / ".delete.lock"
    exc = HoldLockError(errno.EACCES, "the legal holds cannot be locked (why); remedy", str(other))

    assert hold_lock_refusal(exc) == ".delete.lock: the legal holds cannot be locked (why); remedy"


@pytest.mark.parametrize(
    ("number", "status"),
    [(errno.EACCES, 503), (errno.ENOLCK, 503), (errno.ENOSPC, 507)],
)
def test_a_delete_that_could_not_lock(home: Path, number: int, status: int) -> None:
    """Both delete routes answer with this error."""
    failed = DeleteFailedError("x", code="delete_failed", details={"stage": "holds"})
    failed.__cause__ = HoldLockError(
        number, "the legal holds cannot be locked (why); remedy", str(home / "registries")
    )

    refused = StorageWriteError.of_delete(failed)

    assert refused is not None
    assert refused.status_code == status
    assert str(refused) == (
        "Nothing was deleted. registries: the legal holds cannot be locked (why); remedy"
    )
