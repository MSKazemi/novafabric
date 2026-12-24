"""A server export stages in a private folder inside the evidence folder, and a killed one
leaves nothing that the next export or the next ``nova serve`` does not remove.

The kill itself is in ``test_export_live_adversarial.py``; here its leftovers are made by hand.
"""

from __future__ import annotations

import os
import socket
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric._hashutil import sha256_file_prefixed  # noqa: E402
from novafabric._staging import EXPORT_STAGING  # noqa: E402
from novafabric.audit import AuditEventType, AuditLog  # noqa: E402
from novafabric.capture import _run_lock  # noqa: E402
from novafabric.capture.orchestrator import CaptureOrchestrator  # noqa: E402
from novafabric.evidence.bundle import EvidenceBundleBuilder  # noqa: E402
from novafabric.evidence.workspace import sweep_exports  # noqa: E402
from novafabric.kg.consumer import _walk_no_follow  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "server-token-workspace-0123456789"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def evidence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    (home / ".novafabric").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home / ".novafabric"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(home / "dashboard-audit.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(home / "chained-audit.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_EVIDENCE_DIR", str(home / "evidence"))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    (home / "evidence").mkdir()
    return home / "evidence"


@pytest.fixture
def runs(tmp_path: Path) -> Path:
    base = tmp_path / "runs"
    base.mkdir()
    return base


@pytest.fixture
def client(runs: Path, evidence: Path) -> Iterator[TestClient]:
    app = create_app(token=TOKEN, capsule_dir=runs, static_mounted_by_caller=True)
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


def _run(runs: Path) -> str:
    cap = CaptureOrchestrator(base_dir=runs).run(command=[sys.executable, "-c", "pass"])
    return str(cap.capsule_dir.name)


def _export(client: TestClient, kind: str, run: str) -> Any:
    if kind == "single":
        return client.post(f"/api/evidence/{run}", json={"confirmed": True}, headers=HEADERS)
    items = [{"kind": "run", "ref": run, "added_at": "2027-01-02T10:00:00Z"}]
    return client.post(
        "/api/evidence/cart/export", json={"items": items, "confirmed": True}, headers=HEADERS
    )


def _leftover(evidence: Path, name: str, *, lock: str) -> Path:
    """What an export leaves: *lock* is ``held``, ``dropped`` (killed) or ``none``."""
    area = evidence / EXPORT_STAGING
    work = area / name
    (work / "bundle").mkdir(parents=True)
    (work / "bundle" / "trace.jsonl").write_text("content")
    if lock != "none":
        fd = _run_lock.take(area, name)
        assert fd is not None
        if lock == "dropped":
            os.close(fd)  # as the kernel does for a killed process
    return work


@pytest.mark.parametrize("kind", ["cart", "single"])
@pytest.mark.parametrize("fails", [False, True])
def test_an_export_stages_in_a_private_folder_beside_the_bundles(
    client: TestClient, runs: Path, evidence: Path, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch, kind: str, fails: bool,
) -> None:
    run = _run(runs)
    seen: list[Path] = []
    real = EvidenceBundleBuilder._zip_staging

    def watched(self: EvidenceBundleBuilder, staging: Path) -> None:
        seen.append(staging)
        area = evidence / EXPORT_STAGING
        (work,) = [p for p in area.iterdir() if p.is_dir()]
        assert staging.is_relative_to(work)
        assert [p.stat().st_mode & 0o777 for p in (area, work)] == [0o700, 0o700]
        if fails:
            raise OSError("disk full")
        real(self, staging)

    monkeypatch.setattr(EvidenceBundleBuilder, "_zip_staging", watched)
    answer = _export(client, kind, run)
    assert answer.status_code == (500 if fails else 200), answer.text
    assert seen
    left = [p.name for p in evidence.iterdir()]
    assert all(n.endswith(".zip") for n in left) and len(left) == (0 if fails else 1)


@pytest.mark.parametrize("kind", ["cart", "single"])
def test_the_next_export_removes_a_killed_ones_copy_and_no_other(
    client: TestClient, runs: Path, evidence: Path, kind: str
) -> None:
    killed = _leftover(evidence, "KILLED", lock="dropped")
    running = _leftover(evidence, "RUNNING", lock="held")
    unlocked = _leftover(evidence, "UNLOCKED", lock="none")  # may be running: it is new
    elsewhere = _leftover(evidence, "ELSEWHERE", lock="dropped")
    _run_lock.lock_path(elsewhere.parent, "ELSEWHERE").write_text(f"host not-{socket.gethostname()}\n")
    others = evidence / "somebody-elses"
    others.mkdir()
    (others / "file").write_text("x")

    assert _export(client, kind, _run(runs)).status_code == 200
    assert not killed.exists()
    assert not _run_lock.lock_path(killed.parent, "KILLED").exists()
    for kept in (running, unlocked, elsewhere):
        assert (kept / "bundle" / "trace.jsonl").read_text() == "content", kept.name
    assert (others / "file").exists()


def test_a_staging_folder_that_is_a_link_is_neither_swept_nor_used(
    client: TestClient, runs: Path, evidence: Path, tmp_path: Path
) -> None:
    target = tmp_path / "target"
    (target / "KILLED").mkdir(parents=True)
    (target / "KILLED" / "file").write_text("x")
    (evidence / EXPORT_STAGING).symlink_to(target, target_is_directory=True)
    assert _export(client, "cart", _run(runs)).status_code == 500
    assert [p.name for p in target.iterdir()] == ["KILLED"]
    assert (target / "KILLED" / "file").exists()


@pytest.mark.parametrize("audited", [True, False])
def test_a_finished_bundle_is_kept_only_when_the_audit_log_names_it(
    evidence: Path, audited: bool
) -> None:
    """The entry is written just before the bundle is moved: a kill in between."""
    work = _leftover(evidence, "KILLED", lock="dropped")
    bundle = work / "cart-abc-2027-01-02T100000.zip"
    bundle.write_bytes(b"bundle")
    if audited:
        AuditLog(evidence.parent / "chained-audit.jsonl").append(
            event_type=AuditEventType.EVIDENCE_EXPORT, actor="t",
            resource_id=sha256_file_prefixed(bundle), details={},
        )
    sweep_exports(evidence)
    assert not (evidence / EXPORT_STAGING).exists()
    assert [p.name for p in evidence.iterdir()] == ([bundle.name] if audited else [])


def test_a_bundle_that_cannot_be_checked_is_not_removed(
    evidence: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = _leftover(evidence, "KILLED", lock="dropped")
    bundle = work / "cart-abc-2027-01-02T100000.zip"
    bundle.write_bytes(b"bundle")

    def unreadable(*_a: Any, **_k: Any) -> Any:
        raise OSError("the audit log cannot be read")

    with monkeypatch.context() as patched:
        patched.setattr(AuditLog, "select", unreadable)
        sweep_exports(evidence)
    assert bundle.read_bytes() == b"bundle"
    sweep_exports(evidence)
    assert not work.exists()


def test_a_scan_of_a_store_that_holds_the_evidence_folder_skips_staged_copies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = tmp_path / "store"
    monkeypatch.setenv("NOVAFABRIC_EVIDENCE_DIR", str(store / "evidence"))
    staged = store / "evidence" / EXPORT_STAGING / "X" / "run-capsule" / "r1"
    staged.mkdir(parents=True)
    named_alike = store / "r1" / EXPORT_STAGING
    named_alike.mkdir(parents=True)
    found = _walk_no_follow(store)
    assert named_alike in found and store / "evidence" in found
    assert not [p for p in found if p.is_relative_to(store / "evidence" / EXPORT_STAGING)]
