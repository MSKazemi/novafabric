"""An evidence-cart export never replaces an earlier, already audited bundle.

The bundle was named ``cart-<cart_id>-<UTC second>.zip`` and moved into place
with ``os.replace``. The same cart exported twice within one second (a double
click once the first build had finished) wrote the same name, so the first
bundle — whose digest and path the hash-chained audit log had just recorded —
was silently swapped for the second.
"""

from __future__ import annotations

import hashlib
import json
import sys
from collections.abc import Iterator
from datetime import datetime, timezone, tzinfo
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.capture.orchestrator import CaptureOrchestrator  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.serve.routers import evidence_cart  # noqa: E402

SERVER_TOKEN = "server-token-no-overwrite-0123456789"
AUTH_HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {SERVER_TOKEN}"}
URL = "/api/evidence/cart/export"
FROZEN = datetime(2026, 12, 11, 4, 37, 12, tzinfo=timezone.utc)


class _FrozenDatetime(datetime):
    """``datetime`` whose ``now`` is always the same second."""

    @classmethod
    def now(cls, tz: tzinfo | None = None) -> _FrozenDatetime:
        return cls.fromtimestamp(FROZEN.timestamp(), tz=tz)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    h = tmp_path / "home"
    (h / ".novafabric").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: h))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(h / ".novafabric"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(h / "dashboard-audit.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(h / "chained-audit.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_EVIDENCE_DIR", str(h / "evidence"))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    yield h


@pytest.fixture
def capsules(tmp_path: Path) -> Path:
    base = tmp_path / "runs"
    base.mkdir()
    return base


@pytest.fixture
def client(capsules: Path, home: Path) -> Iterator[TestClient]:
    app = create_app(token=SERVER_TOKEN, capsule_dir=capsules, static_mounted_by_caller=True)
    with TestClient(app) as c:
        yield c


def _run(capsules: Path) -> str:
    cap = CaptureOrchestrator(base_dir=capsules).run(command=[sys.executable, "-c", "pass"])
    return str(cap.capsule_dir.name)


def _export(client: TestClient, ref: str) -> dict[str, Any]:
    body = {
        "cart_id": "same-cart",
        "items": [{"kind": "run", "ref": ref, "added_at": "2026-12-11T04:00:00Z"}],
        "confirmed": True,
    }
    r = client.post(URL, json=body, headers=AUTH_HEADERS)
    assert r.status_code == 200, r.text
    result: dict[str, Any] = r.json()
    return result


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_the_same_cart_exported_twice_in_one_second_keeps_both_bundles(
    client: TestClient, capsules: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(evidence_cart, "datetime", _FrozenDatetime)
    ref = _run(capsules)

    first = _export(client, ref)
    second = _export(client, ref)

    first_path, second_path = Path(first["bundle_path"]), Path(second["bundle_path"])
    assert first_path != second_path
    # Each audited path still holds the bytes its audit entry names.
    assert _sha256(first_path) == first["bundle_sha256"]
    assert _sha256(second_path) == second["bundle_sha256"]

    chained = [
        json.loads(line)
        for line in (home / "chained-audit.jsonl").read_text().splitlines()
        if line.strip()
    ]
    exported = [e["details"]["bundle_path"] for e in chained if e["event_type"] == "evidence.export"]
    assert len(exported) == 2
    assert exported.count(str(first_path)) == 1
    assert exported.count(str(second_path)) == 1


def test_a_taken_name_gets_the_next_free_suffix(tmp_path: Path) -> None:
    (tmp_path / "cart-x-2026.zip").write_bytes(b"first")
    (tmp_path / "cart-x-2026-2.zip.partial").write_bytes(b"in progress")

    chosen = evidence_cart._free_bundle_path(tmp_path, "cart-x-2026")

    assert chosen == tmp_path / "cart-x-2026-3.zip"
    assert (tmp_path / "cart-x-2026.zip").read_bytes() == b"first"
