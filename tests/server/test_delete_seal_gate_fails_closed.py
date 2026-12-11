"""The delete gates treat ANY ``.seal`` entry as sealed (fail closed).

Acceptance criteria:

* the governed capsule delete (``server.capsule_delete.check_deletable``) and the
  governed index delete (``metadata_store.run_delete``) refuse with
  ``sealed_capsule`` when ``.seal`` exists by ``lstat`` — a directory, a regular
  file, a dangling symlink, or a symlink to a directory;
* a refused capsule is left on disk, its index row is left in place;
* no ``.seal`` at all is unchanged: deletion is allowed;
* ``NOVAFABRIC_ALLOW_SEALED_DELETE=1`` / ``allow_sealed=True`` still opts out.

Before the fix both gates used ``Path.is_dir()``, which follows links and is False
for a file or a dangling link — so a broken or substituted ``.seal`` made a sealed
capsule look unsealed and the delete went ahead, while ``capsule_seal_verdict``
reports the same capsule as ``invalid``.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from novafabric.audit import AuditLog
from novafabric.metadata_store.run_delete import (
    RunDeleteRefusedError,
    check_runs_deletable,
    delete_runs,
)
from novafabric.metadata_store.sqlite import SQLiteMetadataStore
from novafabric.server import capsule_delete

TENANT = UUID("11111111-1111-4111-8111-111111111111")


def _seal_dir(cap: Path) -> None:
    (cap / ".seal").mkdir()
    (cap / ".seal" / "seal.json").write_text("{}")


def _seal_file(cap: Path) -> None:
    (cap / ".seal").write_text("not a directory")


def _seal_dangling_link(cap: Path) -> None:
    os.symlink(cap / "does-not-exist", cap / ".seal")


def _seal_link_to_dir(cap: Path) -> None:
    target = cap.parent / f"{cap.name}-elsewhere"
    target.mkdir()
    os.symlink(target, cap / ".seal")


SEAL_SHAPES: dict[str, Callable[[Path], None]] = {
    "directory": _seal_dir,
    "regular_file": _seal_file,
    "dangling_symlink": _seal_dangling_link,
    "symlink_to_directory": _seal_link_to_dir,
}


@pytest.fixture
def capsule_dir(tmp_path: Path) -> Path:
    d = tmp_path / "data" / "capsules"
    d.mkdir(parents=True)
    return d


@pytest.fixture(autouse=True)
def _no_sealed_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(capsule_delete.ALLOW_SEALED_ENV, raising=False)


def _make_capsule(capsule_dir: Path, run_id: str) -> Path:
    cap = capsule_dir / run_id
    cap.mkdir()
    (cap / "capsule.yaml").write_text(f"run_id: {run_id}\n")
    return cap


# ── shared helper ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("shape", sorted(SEAL_SHAPES))
def test_sealed_capsule_is_true_for_every_seal_shape(capsule_dir: Path, shape: str) -> None:
    cap = _make_capsule(capsule_dir, "r1")
    SEAL_SHAPES[shape](cap)
    assert os.path.lexists(cap / ".seal")
    assert capsule_delete.sealed_capsule(capsule_dir, "r1") is True


def test_sealed_capsule_is_false_without_a_seal(capsule_dir: Path) -> None:
    _make_capsule(capsule_dir, "r1")
    assert capsule_delete.sealed_capsule(capsule_dir, "r1") is False


def test_sealed_capsule_is_false_for_a_missing_capsule(capsule_dir: Path) -> None:
    assert capsule_delete.sealed_capsule(capsule_dir, "absent") is False


def test_sealed_capsule_fails_closed_when_seal_cannot_be_statted(
    capsule_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _make_capsule(capsule_dir, "r1")
    real_lstat = os.lstat

    def _denied(path: os.PathLike[str] | str, *a: object, **kw: object) -> os.stat_result:
        if Path(path).name == ".seal":
            raise PermissionError(13, "Permission denied", str(path))
        return real_lstat(path)

    monkeypatch.setattr(os, "lstat", _denied)
    assert capsule_delete.sealed_capsule(capsule_dir, "r1") is True


# ── server/capsule_delete.check_deletable ───────────────────────────────────


@pytest.mark.parametrize("shape", sorted(SEAL_SHAPES))
def test_check_deletable_refuses_any_seal_shape(capsule_dir: Path, shape: str) -> None:
    cap = _make_capsule(capsule_dir, "r1")
    SEAL_SHAPES[shape](cap)

    with pytest.raises(capsule_delete.DeleteBlockedError) as ei:
        capsule_delete.check_deletable(capsule_dir, "r1")

    assert ei.value.code == "sealed_capsule"
    assert cap.is_dir()
    assert os.path.lexists(cap / ".seal")


def test_check_deletable_allows_an_unsealed_capsule(capsule_dir: Path) -> None:
    _make_capsule(capsule_dir, "r1")
    capsule_delete.check_deletable(capsule_dir, "r1")  # no raise


@pytest.mark.parametrize("shape", ["regular_file", "dangling_symlink"])
def test_check_deletable_override_still_opts_out(
    capsule_dir: Path, monkeypatch: pytest.MonkeyPatch, shape: str
) -> None:
    cap = _make_capsule(capsule_dir, "r1")
    SEAL_SHAPES[shape](cap)
    monkeypatch.setenv(capsule_delete.ALLOW_SEALED_ENV, "1")
    capsule_delete.check_deletable(capsule_dir, "r1")  # no raise


@pytest.mark.parametrize("shape", ["regular_file", "dangling_symlink"])
def test_v0_delete_refuses_and_keeps_the_capsule(
    capsule_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shape: str
) -> None:
    """End to end over ``DELETE /v0/capsules/{run_id}``: refused, capsule kept."""
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from dataclasses import dataclass

    import yaml
    from fastapi.testclient import TestClient

    from novafabric.server import deps
    from novafabric.server.app import create_app
    from novafabric.server.auth import AuthContext, verify_token
    from novafabric.server.config import ServerConfig
    from novafabric.server.routes import capsules as capsules_routes

    @dataclass
    class _TenantAuth(AuthContext):
        tenant_id: str | None = None

    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "chain-audit.jsonl"))
    with pytest.warns(UserWarning):
        store = SQLiteMetadataStore(db_path=tmp_path / "meta.db")
    store.bootstrap()
    monkeypatch.setattr(capsules_routes, "get_metadata_store_dep", lambda: store)

    app = create_app(ServerConfig(db_path=str(tmp_path / "registry.db"), insecure_no_auth=True))
    app.dependency_overrides[deps.get_capsule_dir] = lambda: capsule_dir
    app.dependency_overrides[verify_token] = lambda: _TenantAuth(
        subject="admin@example.com", roles=["admin"], tenant_id=str(TENANT)
    )
    client = TestClient(app, raise_server_exceptions=False)

    rid = str(uuid4())
    cap = capsule_dir / rid
    cap.mkdir()
    (cap / "capsule.yaml").write_text(
        yaml.safe_dump(
            {
                "schema_version": "0.1.0",
                "run_id": rid,
                "status": "success",
                "created_at": "2026-04-15T10:00:00+00:00",
            }
        )
    )
    (cap / "trace.jsonl").write_text("")
    store.register_run(UUID(rid), TENANT, event_type="run.started")
    SEAL_SHAPES[shape](cap)

    resp = client.delete(f"/v0/capsules/{rid}")

    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "sealed_capsule"
    assert (cap / "capsule.yaml").is_file()
    assert os.path.lexists(cap / ".seal")
    assert store.lookup_run(UUID(rid), TENANT) is not None


# ── metadata_store/run_delete ────────────────────────────────────────────────


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SQLiteMetadataStore:
    monkeypatch.delenv("NOVAFABRIC_API_WORKERS", raising=False)
    with pytest.warns(UserWarning):
        s = SQLiteMetadataStore(db_path=tmp_path / "meta.db")
    s.bootstrap()
    return s


@pytest.fixture
def audit(tmp_path: Path) -> AuditLog:
    return AuditLog(tmp_path / "audit.jsonl")


@pytest.mark.parametrize("shape", sorted(SEAL_SHAPES))
def test_run_delete_refuses_any_seal_shape(
    store: SQLiteMetadataStore, capsule_dir: Path, audit: AuditLog, shape: str
) -> None:
    rid = uuid4()
    store.register_run(rid, TENANT, event_type="run.started")
    cap = _make_capsule(capsule_dir, str(rid))
    SEAL_SHAPES[shape](cap)

    with pytest.raises(RunDeleteRefusedError) as exc:
        delete_runs(store, TENANT, [rid], capsule_dir=capsule_dir, actor="a", audit_log=audit)

    assert [r.code for r in exc.value.refusals] == ["sealed_capsule"]
    assert store.lookup_run(rid, TENANT) is not None
    assert cap.is_dir()
    assert os.path.lexists(cap / ".seal")


def test_run_delete_allows_an_unsealed_capsule(
    store: SQLiteMetadataStore, capsule_dir: Path, audit: AuditLog
) -> None:
    rid = uuid4()
    store.register_run(rid, TENANT, event_type="run.started")
    _make_capsule(capsule_dir, str(rid))

    report = delete_runs(store, TENANT, [rid], capsule_dir=capsule_dir, actor="a", audit_log=audit)

    assert report.deleted == [str(rid)]


def test_run_delete_check_is_empty_when_capsule_dir_absent(capsule_dir: Path) -> None:
    assert check_runs_deletable([uuid4()], capsule_dir=capsule_dir) == []


@pytest.mark.parametrize("shape", ["regular_file", "dangling_symlink"])
def test_run_delete_allow_sealed_still_opts_out(capsule_dir: Path, shape: str) -> None:
    rid = uuid4()
    cap = _make_capsule(capsule_dir, str(rid))
    SEAL_SHAPES[shape](cap)
    assert check_runs_deletable([rid], capsule_dir=capsule_dir, allow_sealed=True) == []
    assert [r.code for r in check_runs_deletable([rid], capsule_dir=capsule_dir)] == [
        "sealed_capsule"
    ]
