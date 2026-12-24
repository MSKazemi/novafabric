"""ADR-0206 P2 wiring — capsule delete and index delete go through one governed path.

Covers ``DELETE /v0/capsules/{id}``, ``POST /v0/capsules/bulk-delete`` and serve's
``DELETE /api/runs/{id}``: success removes capsule + runs-cache + MetadataStore rows;
holds / WORM / seal refuse (nothing deleted, ``run.index_delete_refused`` audited);
a missing run is a 404; a failure midway restores the capsule so index and files
agree; a purge failure leaves hidden residue, never a visible capsule.
"""

from __future__ import annotations

import functools
import json
import os
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
import yaml

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.metadata_store.sqlite import SQLiteMetadataStore  # noqa: E402
from novafabric.server import capsule_delete, capsule_index  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.auth import AuthContext, verify_token  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402
from novafabric.storage._local_worm import LocalWormAdapter  # noqa: E402

TENANT = UUID("11111111-1111-4111-8111-111111111111")


@dataclass
class _TenantAuth(AuthContext):
    tenant_id: str | None = None


def _write_capsule(capsule_dir: Path, run_id: str) -> Path:
    cdir = capsule_dir / run_id
    cdir.mkdir(parents=True, exist_ok=True)
    (cdir / "capsule.yaml").write_text(
        yaml.safe_dump(
            {
                "schema_version": "0.1.0",
                "run_id": run_id,
                "status": "success",
                "created_at": "2026-04-15T10:00:00+00:00",
            }
        )
    )
    (cdir / "trace.jsonl").write_text("")
    return cdir


def _add_hold(capsule_dir: Path) -> None:
    reg = capsule_dir.parent / "registries" / "legal"
    reg.mkdir(parents=True, exist_ok=True)
    (reg / "holds.jsonl").write_text(
        json.dumps({"hold_id": "HOLD-1", "released_at": None}) + "\n"
    )


def _audit_events(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()]


def _event_types(path: Path) -> list[str]:
    return [e["event_type"] for e in _audit_events(path)]


def _cache_count(db_path: Path, run_id: str) -> int:
    conn = sqlite3.connect(db_path)
    try:
        return int(
            conn.execute("SELECT COUNT(*) FROM runs_cache WHERE run_id=?", (run_id,)).fetchone()[0]
        )
    finally:
        conn.close()


@pytest.fixture
def capsule_dir(tmp_path: Path) -> Path:
    d = tmp_path / "data" / "capsules"
    d.mkdir(parents=True)
    return d


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "registry.db"


@pytest.fixture
def chain(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Hash-chained audit log path used by the governed path."""
    p = tmp_path / "chain-audit.jsonl"
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(p))
    return p


@pytest.fixture
def store(tmp_path: Path) -> SQLiteMetadataStore:
    with pytest.warns(UserWarning):
        s = SQLiteMetadataStore(db_path=tmp_path / "meta.db")
    s.bootstrap()
    return s


@pytest.fixture
def client(
    db_path: Path,
    capsule_dir: Path,
    store: SQLiteMetadataStore,
    chain: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> TestClient:
    from novafabric.server import deps
    from novafabric.server.routes import capsules as capsules_routes

    # The route resolves the store like the upload path does (a direct call).
    monkeypatch.setattr(capsules_routes, "get_metadata_store_dep", lambda: store)

    app = create_app(ServerConfig(db_path=str(db_path), insecure_no_auth=True))
    app.dependency_overrides[deps.get_capsule_dir] = lambda: capsule_dir
    app.dependency_overrides[verify_token] = lambda: _TenantAuth(
        subject="admin@example.com", roles=["admin"], tenant_id=str(TENANT)
    )
    return TestClient(app, raise_server_exceptions=False)


def _seed(client: TestClient, store: SQLiteMetadataStore, capsule_dir: Path) -> str:
    """A capsule with a runs-cache row and a MetadataStore row."""
    rid = str(uuid4())
    _write_capsule(capsule_dir, rid)
    assert client.get("/v0/capsules").status_code == 200  # populate runs-cache
    store.register_run(UUID(rid), TENANT, event_type="run.started")
    return rid


def _store_rows(store: SQLiteMetadataStore) -> int:
    with sqlite3.connect(store._db_path) as c:
        return int(c.execute("SELECT COUNT(*) FROM runs").fetchone()[0])


# ----------------------------------------------------------------------- v0 single


def test_delete_removes_capsule_cache_and_metadata_rows_and_audits(
    client: TestClient, store: SQLiteMetadataStore, capsule_dir: Path, db_path: Path, chain: Path
) -> None:
    rid = _seed(client, store, capsule_dir)
    assert _cache_count(db_path, rid) == 1 and _store_rows(store) == 1

    resp = client.delete(f"/v0/capsules/{rid}")

    assert resp.status_code == 200, resp.text
    assert not (capsule_dir / rid).exists()
    assert _cache_count(db_path, rid) == 0
    assert _store_rows(store) == 0
    ev = [e for e in _audit_events(chain) if e["event_type"] == "run.index_delete"]
    assert len(ev) == 1 and ev[0]["resource_id"] == rid
    assert ev[0]["details"]["scope"] == "metadata_index"
    # the tombstone area is left empty on success
    assert list((capsule_dir.parent / ".deleting").iterdir()) == []


def test_held_refuses_deletes_nothing_and_audits_refusal(
    client: TestClient, store: SQLiteMetadataStore, capsule_dir: Path, db_path: Path, chain: Path
) -> None:
    rid = _seed(client, store, capsule_dir)
    _add_hold(capsule_dir)

    resp = client.delete(f"/v0/capsules/{rid}")

    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "legal_hold_active"
    assert (capsule_dir / rid / "capsule.yaml").exists()
    assert _cache_count(db_path, rid) == 1 and _store_rows(store) == 1
    assert _event_types(chain) == ["run.index_delete_refused"]
    ev = _audit_events(chain)[0]
    assert ev["details"]["refusals"][0]["code"] == "legal_hold_active"


def test_sealed_capsule_refused_by_default(
    client: TestClient, store: SQLiteMetadataStore, capsule_dir: Path, db_path: Path, chain: Path
) -> None:
    rid = _seed(client, store, capsule_dir)
    (capsule_dir / rid / ".seal").mkdir()

    resp = client.delete(f"/v0/capsules/{rid}")

    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "sealed_capsule"
    assert (capsule_dir / rid / ".seal").is_dir()
    assert _cache_count(db_path, rid) == 1 and _store_rows(store) == 1
    assert _event_types(chain) == ["run.index_delete_refused"]


def test_sealed_capsule_deletable_when_policy_explicitly_allows(
    client: TestClient,
    store: SQLiteMetadataStore,
    capsule_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rid = _seed(client, store, capsule_dir)
    (capsule_dir / rid / ".seal").mkdir()
    monkeypatch.setenv(capsule_delete.ALLOW_SEALED_ENV, "1")

    assert client.delete(f"/v0/capsules/{rid}").status_code == 200
    assert not (capsule_dir / rid).exists() and _store_rows(store) == 0


def test_hold_beats_allow_sealed(
    capsule_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_capsule(capsule_dir, "r1")
    (capsule_dir / "r1" / ".seal").mkdir()
    _add_hold(capsule_dir)
    monkeypatch.setenv(capsule_delete.ALLOW_SEALED_ENV, "1")
    with pytest.raises(capsule_delete.DeleteBlockedError) as ei:
        capsule_delete.check_deletable(capsule_dir, "r1")
    assert ei.value.code == "legal_hold_active"


def test_worm_locked_refused(
    client: TestClient, store: SQLiteMetadataStore, capsule_dir: Path, chain: Path
) -> None:
    rid = _seed(client, store, capsule_dir)
    reg = capsule_dir.parent / "registries" / "default"
    reg.mkdir(parents=True)
    LocalWormAdapter(reg / "worm.db").put(rid, b"x", retention_days=30)

    resp = client.delete(f"/v0/capsules/{rid}")

    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "worm_hold"
    assert (capsule_dir / rid).is_dir() and _store_rows(store) == 1
    assert _event_types(chain) == ["run.index_delete_refused"]


def test_corrupt_worm_db_refuses_delete_and_preserves_indexes(
    client: TestClient,
    store: SQLiteMetadataStore,
    capsule_dir: Path,
    db_path: Path,
    chain: Path,
) -> None:
    """PR #158: 409 worm_state_unavailable; capsule, runs-cache and store rows kept."""
    rid = _seed(client, store, capsule_dir)
    reg = capsule_dir.parent / "registries" / "default"
    reg.mkdir(parents=True)
    (reg / "worm.db").write_bytes(b"not a sqlite database")

    resp = client.delete(f"/v0/capsules/{rid}")

    assert resp.status_code == 409, resp.text
    assert resp.json()["error"]["code"] == "worm_state_unavailable"
    assert (capsule_dir / rid / "capsule.yaml").exists()
    assert _cache_count(db_path, rid) == 1 and _store_rows(store) == 1
    assert _event_types(chain) == ["run.index_delete_refused"]
    assert _audit_events(chain)[0]["details"]["refusals"][0]["code"] == "worm_state_unavailable"


def test_worm_read_exception_refuses_even_with_sealed_delete_override(
    capsule_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An I/O error inside the WORM read refuses; the seal opt-out does not bypass it."""
    from novafabric.storage import _local_worm

    _write_capsule(capsule_dir, "r1")
    reg = capsule_dir.parent / "registries" / "default"
    reg.mkdir(parents=True)
    LocalWormAdapter(reg / "worm.db")
    monkeypatch.setenv(capsule_delete.ALLOW_SEALED_ENV, "1")

    def unreadable(*_: Any, **__: Any) -> Any:
        raise OSError("injected WORM read error")

    monkeypatch.setattr(_local_worm.sqlite3, "connect", unreadable)
    with pytest.raises(capsule_delete.DeleteBlockedError) as ei:
        capsule_delete.check_deletable(capsule_dir, "r1")
    assert ei.value.code == "worm_state_unavailable"
    assert ei.value.details["worm_db"] == str(reg / "worm.db")
    assert "injected WORM read error" in str(ei.value.details["reason"])
    assert (capsule_dir / "r1" / "capsule.yaml").exists()


def test_missing_run_404_nothing_audited(client: TestClient, chain: Path) -> None:
    assert client.delete(f"/v0/capsules/{uuid4()}").status_code == 404
    assert _audit_events(chain) == []


def test_index_failure_midway_restores_capsule_and_cache(
    client: TestClient,
    store: SQLiteMetadataStore,
    capsule_dir: Path,
    db_path: Path,
    chain: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rid = _seed(client, store, capsule_dir)

    def boom(self: Any, run_id: UUID, tenant_id: UUID) -> int:
        raise RuntimeError("metadata store down")

    with monkeypatch.context() as m:
        m.setattr(SQLiteMetadataStore, "delete_run", boom)
        resp = client.delete(f"/v0/capsules/{rid}")

    assert resp.status_code == 500
    # capsule is back, runs-cache re-healed, store row untouched: all agree
    assert (capsule_dir / rid / "capsule.yaml").exists()
    assert _cache_count(db_path, rid) == 1
    assert _store_rows(store) == 1
    assert "run.index_delete" not in _event_types(chain)
    # and a retry once the store is healthy succeeds
    assert client.delete(f"/v0/capsules/{rid}").status_code == 200
    assert _store_rows(store) == 0


def test_failure_is_audited_in_serve_audit(
    client: TestClient,
    store: SQLiteMetadataStore,
    capsule_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from novafabric._paths import dashboard_audit_path

    rid = _seed(client, store, capsule_dir)
    monkeypatch.setattr(
        SQLiteMetadataStore,
        "delete_run",
        lambda self, a, b: (_ for _ in ()).throw(RuntimeError("x")),
    )
    assert client.delete(f"/v0/capsules/{rid}").status_code == 500
    entries = [
        json.loads(x) for x in dashboard_audit_path().read_text().splitlines() if x.strip()
    ]
    failed = [e for e in entries if e["action"] == "capsule_delete_failed"]
    assert len(failed) == 1 and failed[0]["args"]["code"] == "delete_failed"


# ----------------------------------------------------------------------- v0 bulk


def test_bulk_hold_refuses_every_item_and_deletes_nothing(
    client: TestClient, store: SQLiteMetadataStore, capsule_dir: Path, chain: Path
) -> None:
    ids = [_seed(client, store, capsule_dir) for _ in range(2)]
    _add_hold(capsule_dir)

    resp = client.post("/v0/capsules/bulk-delete", json={"run_ids": ids})

    assert resp.status_code == 200
    body = resp.json()
    assert body["summary"]["held"] == 2 and body["summary"]["deleted"] == 0
    assert all((capsule_dir / i / "capsule.yaml").exists() for i in ids)
    assert _store_rows(store) == 2
    refused = [e for e in _audit_events(chain) if e["event_type"] == "run.index_delete_refused"]
    assert len(refused) == 1 and len(refused[0]["details"]["refusals"]) == 2


def test_bulk_delete_corrupt_worm_db_refuses_every_run(
    client: TestClient, store: SQLiteMetadataStore, capsule_dir: Path, chain: Path
) -> None:
    """PR #158: every bulk item is held with worm_state_unavailable; nothing deleted."""
    ids = [_seed(client, store, capsule_dir) for _ in range(2)]
    reg = capsule_dir.parent / "registries" / "default"
    reg.mkdir(parents=True)
    (reg / "worm.db").write_bytes(b"not a sqlite database")

    resp = client.post("/v0/capsules/bulk-delete", json={"run_ids": ids})

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["summary"]["held"] == 2 and body["summary"]["deleted"] == 0
    assert {row["code"] for row in body["results"]} == {"worm_state_unavailable"}
    assert all((capsule_dir / rid / "capsule.yaml").exists() for rid in ids)
    assert _store_rows(store) == 2
    assert _event_types(chain) == ["run.index_delete_refused"]


def test_bulk_mixed_sealed_item_held_others_deleted(
    client: TestClient, store: SQLiteMetadataStore, capsule_dir: Path, chain: Path
) -> None:
    a, b = _seed(client, store, capsule_dir), _seed(client, store, capsule_dir)
    (capsule_dir / b / ".seal").mkdir()

    resp = client.post("/v0/capsules/bulk-delete", json={"run_ids": [a, b]})

    out = {r["run_id"]: r for r in resp.json()["results"]}
    assert out[a]["outcome"] == "deleted"
    assert out[b] == {"run_id": b, "outcome": "held", "code": "sealed_capsule"}
    assert not (capsule_dir / a).exists() and (capsule_dir / b).exists()
    assert _store_rows(store) == 1
    types = _event_types(chain)
    assert types.count("run.index_delete") == 1
    assert types.count("run.index_delete_refused") == 1


def test_bulk_partial_failure_reports_item_error_and_restores_it(
    client: TestClient,
    store: SQLiteMetadataStore,
    capsule_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a, b = _seed(client, store, capsule_dir), _seed(client, store, capsule_dir)
    real = SQLiteMetadataStore.delete_run

    def flaky(self: Any, run_id: UUID, tenant_id: UUID) -> int:
        if str(run_id) == b:
            raise RuntimeError("boom")
        return real(self, run_id, tenant_id)

    monkeypatch.setattr(SQLiteMetadataStore, "delete_run", flaky)
    resp = client.post("/v0/capsules/bulk-delete", json={"run_ids": [a, b]})

    body = resp.json()
    out = {r["run_id"]: r for r in body["results"]}
    assert out[a]["outcome"] == "deleted"
    assert out[b]["outcome"] == "error" and out[b]["code"] == "delete_failed"
    assert body["summary"]["errors"] == 1
    assert (capsule_dir / b / "capsule.yaml").exists() and not (capsule_dir / a).exists()
    assert _store_rows(store) == 1  # b's row and capsule both survive


def _index_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(self: Any, run_id: UUID, tenant_id: UUID) -> int:
        raise RuntimeError("/srv/secret/meta.db is locked")

    monkeypatch.setattr(SQLiteMetadataStore, "delete_run", fail)


def test_a_failed_delete_answers_its_code_without_any_path(
    client: TestClient,
    store: SQLiteMetadataStore,
    capsule_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    rid = _seed(client, store, capsule_dir)
    _index_fails(monkeypatch)

    resp = client.delete(f"/v0/capsules/{rid}")

    assert resp.status_code == 500
    assert resp.json()["error"]["code"] == "delete_failed", resp.text
    assert "/srv/secret" not in resp.text and str(tmp_path) not in resp.text
    assert "/srv/secret/meta.db is locked" in caplog.text


def test_a_bulk_item_failure_quotes_no_error_text(
    client: TestClient,
    store: SQLiteMetadataStore,
    capsule_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    rid = _seed(client, store, capsule_dir)
    _index_fails(monkeypatch)

    resp = client.post("/v0/capsules/bulk-delete", json={"run_ids": [rid]})

    item = resp.json()["results"][0]
    assert (item["outcome"], item["code"]) == ("error", "delete_failed")
    assert "/srv/secret" not in resp.text and str(tmp_path) not in resp.text
    assert "/srv/secret/meta.db is locked" in caplog.text


def test_a_stranded_copy_is_named_without_its_directory(
    client: TestClient,
    capsule_dir: Path,
    db_path: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _write_capsule(capsule_dir, "r1")
    _make_inconsistent(capsule_dir, db_path, monkeypatch)
    monkeypatch.undo()
    tomb = capsule_delete.inconsistent_tombstones(capsule_dir, "r1")[0]

    single = client.delete("/v0/capsules/r1")
    bulk = client.post("/v0/capsules/bulk-delete", json={"run_ids": ["r1"]})

    assert single.status_code == 409, single.text
    assert single.json()["error"]["details"] == {"tombstone": tomb.name}
    assert tomb.name in bulk.json()["results"][0]["message"]
    for resp in (single, bulk):
        assert str(tmp_path) not in resp.text
    assert str(tomb) in caplog.text


# ------------------------------------------------------------ core ordering/recovery


def test_rollback_failure_is_inconsistent_and_names_tombstone(
    capsule_dir: Path, db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_capsule(capsule_dir, "r1")
    conn = capsule_index.open_index(db_path)
    real_rename = os.rename
    calls = {"n": 0}

    def rename(src: Any, dst: Any) -> None:
        calls["n"] += 1
        if Path(dst) == capsule_dir / "r1":  # the rename-back
            raise OSError("disk gone")
        real_rename(src, dst)

    def bad_remove(c: Any, run_id: str) -> None:
        raise RuntimeError("index down")

    monkeypatch.setattr(os, "rename", rename)
    monkeypatch.setattr(capsule_index, "remove_run", bad_remove)
    with pytest.raises(capsule_delete.DeleteFailedError) as ei:
        capsule_delete.execute_delete(capsule_dir, "r1", conn)
    conn.close()
    assert ei.value.code == "delete_inconsistent"
    tomb = Path(str(ei.value.details["tombstone"]))
    assert (tomb / "capsule.yaml").exists()  # bytes preserved for an operator
    assert not (capsule_dir / "r1").exists()


def _make_inconsistent(
    capsule_dir: Path, db_path: Path, monkeypatch: pytest.MonkeyPatch, run_id: str = "r1"
) -> capsule_delete.DeleteFailedError:
    """Drive a delete whose index step AND rollback both fail."""
    conn = capsule_index.open_index(db_path)
    real_rename = os.rename

    def rename(src: Any, dst: Any) -> None:
        if Path(dst) == capsule_dir / run_id:
            raise OSError("disk gone")
        real_rename(src, dst)

    def bad_remove(c: Any, rid: str) -> None:
        raise RuntimeError("index down")

    with monkeypatch.context() as m:
        m.setattr(os, "rename", rename)
        m.setattr(capsule_index, "remove_run", bad_remove)
        with pytest.raises(capsule_delete.DeleteFailedError) as ei:
            capsule_delete.execute_delete(capsule_dir, run_id, conn)
    conn.close()
    return ei.value


def test_inconsistent_tombstone_is_never_reaped(
    capsule_dir: Path, db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tombstone is the capsule's ONLY copy: age must never make it reapable."""
    _write_capsule(capsule_dir, "r1")
    err = _make_inconsistent(capsule_dir, db_path, monkeypatch)
    tomb = Path(str(err.details["tombstone"]))
    far = time.time() + 365 * 86400
    capsule_delete.reap_tombstones(capsule_dir, now=far)
    assert (tomb / "capsule.yaml").exists(), "reaper destroyed the only copy"
    assert tomb.name.endswith(".inconsistent")
    assert str(tomb) in str(err)  # operator text names the FINAL path
    # a later delete of ANOTHER capsule (which reaps first) leaves it too
    _write_capsule(capsule_dir, "r2")
    capsule_delete.execute_delete(capsule_dir, "r2", None)
    assert (tomb / "capsule.yaml").exists()


def test_reaper_still_reaps_old_orphans_but_spares_inconsistent_beside_them(
    capsule_dir: Path, db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_capsule(capsule_dir, "r1")
    err = _make_inconsistent(capsule_dir, db_path, monkeypatch)
    tomb = Path(str(err.details["tombstone"]))
    base = tomb.parent
    old = base / f"orphan.{int(time.time()) - 7200}.deadbeef"
    young = base / f"orphan2.{int(time.time())}.deadbeef"
    old.mkdir()
    young.mkdir()
    assert capsule_delete.reap_tombstones(capsule_dir) == 1  # only the old orphan
    assert not old.exists() and young.is_dir() and tomb.is_dir()


def test_retry_while_inconsistent_tombstone_exists_is_refused(
    capsule_dir: Path, db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_capsule(capsule_dir, "r1")
    err = _make_inconsistent(capsule_dir, db_path, monkeypatch)
    tomb = Path(str(err.details["tombstone"]))
    # a visible copy reappears (e.g. partially restored); a retry must not
    # create a second tombstone or mask the first
    _write_capsule(capsule_dir, "r1")
    conn = capsule_index.open_index(db_path)
    with pytest.raises(capsule_delete.DeleteFailedError) as ei:
        capsule_delete.execute_delete(capsule_dir, "r1", conn)
    conn.close()
    assert ei.value.code == "delete_inconsistent_pending"
    assert str(tomb) in str(ei.value)
    assert (capsule_dir / "r1" / "capsule.yaml").exists()
    assert [p.name for p in tomb.parent.iterdir() if p.is_dir()] == [tomb.name]


def test_inconsistent_http_audit_names_final_path_and_retry_is_not_404(
    client: TestClient,
    store: SQLiteMetadataStore,
    capsule_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from novafabric._paths import dashboard_audit_path

    rid = _seed(client, store, capsule_dir)
    real_rename = os.rename

    def rename(src: Any, dst: Any) -> None:
        if Path(dst) == capsule_dir / rid:
            raise OSError("disk gone")
        real_rename(src, dst)

    with monkeypatch.context() as m:
        m.setattr(os, "rename", rename)
        m.setattr(
            SQLiteMetadataStore,
            "delete_run",
            lambda self, a, b: (_ for _ in ()).throw(RuntimeError("x")),
        )
        resp = client.delete(f"/v0/capsules/{rid}")
    assert resp.status_code == 500
    entries = [
        json.loads(x) for x in dashboard_audit_path().read_text().splitlines() if x.strip()
    ]
    failed = [e for e in entries if e["action"] == "capsule_delete_failed"]
    assert failed[0]["args"]["code"] == "delete_inconsistent"
    tomb = Path(failed[0]["args"]["tombstone"])
    assert tomb.name.endswith(".inconsistent")
    assert (tomb / "capsule.yaml").exists()
    # retry: not a bare 404 that hides the stranded bytes
    again = client.delete(f"/v0/capsules/{rid}")
    assert again.status_code == 409
    assert tomb.name in again.text and str(tomb) not in again.text


def test_tombstone_rename_failure_changes_nothing(
    capsule_dir: Path, db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_capsule(capsule_dir, "r1")
    conn = capsule_index.open_index(db_path)

    def rename(src: Any, dst: Any) -> None:
        raise OSError("EXDEV")

    monkeypatch.setattr(os, "rename", rename)
    with pytest.raises(capsule_delete.DeleteFailedError) as ei:
        capsule_delete.execute_delete(capsule_dir, "r1", conn)
    conn.close()
    assert ei.value.code == "delete_failed" and ei.value.details["stage"] == "tombstone"
    assert (capsule_dir / "r1" / "capsule.yaml").exists()


def test_purge_failure_leaves_hidden_residue_then_reaped(
    capsule_dir: Path, db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_capsule(capsule_dir, "r1")
    conn = capsule_index.open_index(db_path)

    def nope(path: Any, *a: Any, **k: Any) -> None:
        raise OSError("busy")

    monkeypatch.setattr(capsule_delete.shutil, "rmtree", nope)
    out = capsule_delete.execute_delete(capsule_dir, "r1", conn)
    conn.close()
    monkeypatch.undo()

    assert out.residue is not None and Path(out.residue).is_dir()
    assert not (capsule_dir / "r1").exists()  # never visible again
    # a young tombstone is left (a sibling might still roll back) ...
    assert capsule_delete.reap_tombstones(capsule_dir) == 0
    # ... an old one is reaped
    far = time.time() + capsule_delete.TOMBSTONE_REAP_AFTER_S + 10
    assert capsule_delete.reap_tombstones(capsule_dir, now=far) == 1
    assert not Path(out.residue).exists()


def test_reap_ignores_foreign_names(capsule_dir: Path) -> None:
    base = capsule_dir.parent / capsule_delete.TOMBSTONE_DIRNAME
    base.mkdir()
    (base / "not-a-tombstone").mkdir()
    assert capsule_delete.reap_tombstones(capsule_dir, now=time.time() + 1e9) == 0
    assert capsule_delete.reap_tombstones(capsule_dir / "x" / "y") == 0


def test_non_uuid_run_id_skips_store(
    capsule_dir: Path, store: SQLiteMetadataStore, chain: Path
) -> None:
    _write_capsule(capsule_dir, "01ULIDSTYLE000000000000")
    out = capsule_delete.execute_delete(
        capsule_dir, "01ULIDSTYLE000000000000", None, store=store, tenant_id=TENANT
    )
    assert out.metadata_rows_removed == 0
    assert _audit_events(chain) == []


def test_audit_failure_never_undoes_delete(
    capsule_dir: Path, store: SQLiteMetadataStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    rid = uuid4()
    _write_capsule(capsule_dir, str(rid))
    store.register_run(rid, TENANT, event_type="run.started")

    class Broken:
        def append(self, **kw: Any) -> None:
            raise OSError("log read-only")

    out = capsule_delete.execute_delete(
        capsule_dir, str(rid), None, store=store, tenant_id=TENANT, audit_log=Broken()  # type: ignore[arg-type]
    )
    assert out.metadata_rows_removed == 1 and not (capsule_dir / str(rid)).exists()


@pytest.mark.parametrize("fails", [True, False])
def test_metadata_rows_follow_the_capsule_when_derived_rows_fail(
    capsule_dir: Path, store: SQLiteMetadataStore, chain: Path, fails: bool
) -> None:
    rid = uuid4()
    _write_capsule(capsule_dir, str(rid))
    store.register_run(rid, TENANT, event_type="run.started")
    store.record_signature(rid, TENANT, "sig", {"k": "v"})

    def drop_rows() -> None:
        if fails:
            raise sqlite3.OperationalError("lineage store refused")

    def rows() -> tuple[int, int]:
        with sqlite3.connect(store._db_path) as c:
            sigs = c.execute("SELECT COUNT(*) FROM signatures").fetchone()[0]
        return _store_rows(store), int(sigs)

    delete = functools.partial(
        capsule_delete.execute_delete,
        capsule_dir, str(rid), None, store=store, tenant_id=TENANT, drop_rows=drop_rows,
    )
    if fails:
        with pytest.raises(capsule_delete.DeleteFailedError):
            delete()
        assert (capsule_dir / str(rid)).is_dir() and rows() == (1, 1)
    else:
        assert delete().metadata_rows_removed == 1
        assert not (capsule_dir / str(rid)).exists() and rows() == (0, 0)


# ------------------------------------------------------------------------- serve


VALID_TOKEN = "test-token-governed-del"
H = {"host": "127.0.0.1:4321"}
AUTH_HEADERS = {**H, "Authorization": f"Bearer {VALID_TOKEN}"}


def _serve_client(tmp_path: Path, capsule_dir: Path) -> TestClient:
    from novafabric.serve.app import create_app as create_serve

    app = create_serve(
        capsule_dir=capsule_dir,
        token=VALID_TOKEN,
        db_path=tmp_path / "serve-registry.db",
        static_dir=None,
    )
    return TestClient(app)


def test_serve_delete_removes_runs_cache_row(
    tmp_path: Path, capsule_dir: Path, chain: Path
) -> None:
    _write_capsule(capsule_dir, "srv1")
    db = tmp_path / "serve-registry.db"
    conn = capsule_index.open_index(db)
    capsule_index.upsert_capsule(conn, capsule_dir, "srv1", {"status": "success"})
    conn.close()
    with _serve_client(tmp_path, capsule_dir) as tc:
        r = tc.delete("/api/runs/srv1", headers=AUTH_HEADERS)
    assert r.status_code == 200, r.text
    assert not (capsule_dir / "srv1").exists()
    assert _cache_count(db, "srv1") == 0


def test_serve_delete_refuses_sealed_and_worm(
    tmp_path: Path, capsule_dir: Path, chain: Path
) -> None:
    _write_capsule(capsule_dir, "sealed1")
    (capsule_dir / "sealed1" / ".seal").mkdir()
    _write_capsule(capsule_dir, "worm1")
    reg = capsule_dir.parent / "registries" / "default"
    reg.mkdir(parents=True)
    LocalWormAdapter(reg / "worm.db").put("worm1", b"x", retention_days=30)
    with _serve_client(tmp_path, capsule_dir) as tc:
        for rid in ("sealed1", "worm1"):
            r = tc.delete(
                f"/api/runs/{rid}", params={"force": "true"}, headers=AUTH_HEADERS
            )
            assert r.status_code == 409, r.text
            assert (capsule_dir / rid).is_dir()
    assert _event_types(chain) == ["run.index_delete_refused"] * 2


def test_serve_delete_corrupt_worm_db_refuses_even_with_force(
    tmp_path: Path, capsule_dir: Path, chain: Path
) -> None:
    """PR #158: serve's 409 names worm_state_unavailable; force does not override it."""
    _write_capsule(capsule_dir, "srv1")
    reg = capsule_dir.parent / "registries" / "default"
    reg.mkdir(parents=True)
    (reg / "worm.db").write_bytes(b"not a sqlite database")
    with _serve_client(tmp_path, capsule_dir) as tc:
        resp = tc.delete(
            "/api/runs/srv1", params={"force": "true"}, headers=AUTH_HEADERS
        )
    assert resp.status_code == 409, resp.text
    assert "worm_state_unavailable" in resp.text
    assert (capsule_dir / "srv1" / "capsule.yaml").exists()
    assert _event_types(chain) == ["run.index_delete_refused"]


# ---- residual gaps (ADR-0206 P2): plain tombstone safety + serve 409 ----


def _plain_tombstone(capsule_dir: Path, run_id: str, *, age_s: float = 7200) -> Path:
    """A plain (reapable-by-name) tombstone: marking AND rollback both failed."""
    base = capsule_dir.parent / capsule_delete.TOMBSTONE_DIRNAME
    base.mkdir(exist_ok=True)
    tomb = base / f"{run_id}.{int(time.time() - age_s)}.cafef00d"
    tomb.mkdir()
    (tomb / "capsule.yaml").write_text("run_id: x\n")
    return tomb


def _write_audit(path: Path, *entries: tuple[str, str]) -> None:
    path.write_text(
        "".join(json.dumps({"action": a, "args": {"run_id": r}}) + "\n" for a, r in entries)
    )


def test_double_rename_failure_end_to_end_plain_tombstone_survives_reaper(
    capsule_dir: Path, db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_capsule(capsule_dir, "r1")
    conn = capsule_index.open_index(db_path)
    capsule_index.upsert_capsule(conn, capsule_dir, "r1", {"status": "success"})
    real_rename = os.rename

    def rename(src: Any, dst: Any) -> None:
        if str(dst).endswith(capsule_delete.INCONSISTENT_SUFFIX) or Path(dst) == capsule_dir / "r1":
            raise OSError("disk gone")
        real_rename(src, dst)

    def bad_remove(c: Any, rid: str) -> None:
        raise RuntimeError("index down")

    with monkeypatch.context() as m:
        m.setattr(os, "rename", rename)
        m.setattr(capsule_index, "remove_run", bad_remove)
        with pytest.raises(capsule_delete.DeleteFailedError) as ei:
            capsule_delete.execute_delete(capsule_dir, "r1", conn)
    tomb = Path(str(ei.value.details["tombstone"]))
    assert not tomb.name.endswith(".inconsistent")
    far = time.time() + 365 * 86400
    assert capsule_delete.reap_tombstones(capsule_dir, now=far, conn=conn) == 0
    conn.close()
    assert (tomb / "capsule.yaml").exists(), "reaper destroyed the only copy"


def test_reaper_keeps_old_tombstone_with_runs_cache_row(capsule_dir: Path, db_path: Path) -> None:
    _write_capsule(capsule_dir, "r1")
    conn = capsule_index.open_index(db_path)
    capsule_index.upsert_capsule(conn, capsule_dir, "r1", {"status": "success"})
    tomb = _plain_tombstone(capsule_dir, "r1")
    assert capsule_delete.reap_tombstones(capsule_dir, conn=conn) == 0
    assert tomb.is_dir()
    capsule_index.remove_run(conn, "r1")  # row gone: now a genuine orphan
    conn.commit()
    assert capsule_delete.reap_tombstones(capsule_dir, conn=conn) == 1
    conn.close()
    assert not tomb.exists()


def test_reaper_keeps_old_tombstone_with_metadata_store_row(
    capsule_dir: Path, store: SQLiteMetadataStore
) -> None:
    rid = str(uuid4())
    store.register_run(UUID(rid), TENANT, event_type="run.started")
    tomb = _plain_tombstone(capsule_dir, rid)
    assert capsule_delete.reap_tombstones(capsule_dir, store=store, tenant_id=TENANT) == 0
    assert tomb.is_dir()
    store.delete_run(UUID(rid), TENANT)
    assert capsule_delete.reap_tombstones(capsule_dir, store=store, tenant_id=TENANT) == 1


def test_reaper_keeps_tombstone_with_unfinished_delete_audit_entry(
    capsule_dir: Path, tmp_path: Path
) -> None:
    audit = tmp_path / "audit.jsonl"
    tomb = _plain_tombstone(capsule_dir, "r1")
    done = _plain_tombstone(capsule_dir, "r2")
    _write_audit(
        audit,
        ("capsule_delete_failed", "r1"),  # never finished
        ("capsule_delete_failed", "r2"),
        ("capsule_delete", "r2"),  # failed, then retried successfully
    )
    assert capsule_delete.reap_tombstones(capsule_dir, audit_path=audit) == 1
    assert tomb.is_dir() and not done.exists()


def test_reaper_fails_safe_on_unreadable_index_or_audit(
    capsule_dir: Path, db_path: Path, tmp_path: Path
) -> None:
    tomb = _plain_tombstone(capsule_dir, "r1")
    conn = capsule_index.open_index(db_path)
    conn.close()  # every query now raises
    assert capsule_delete.reap_tombstones(capsule_dir, conn=conn) == 0
    assert tomb.is_dir()
    bad = tmp_path / "bad-audit.jsonl"
    bad.write_text("{not json\n")
    assert capsule_delete.reap_tombstones(capsule_dir, audit_path=bad) == 0
    assert tomb.is_dir()


def test_reaper_leaves_young_tombstone_untouched(capsule_dir: Path, db_path: Path) -> None:
    tomb = _plain_tombstone(capsule_dir, "r1", age_s=5)
    conn = capsule_index.open_index(db_path)
    assert capsule_delete.reap_tombstones(capsule_dir, conn=conn) == 0
    conn.close()
    assert tomb.is_dir()


def test_serve_retry_with_inconsistent_tombstone_is_409_not_404(
    tmp_path: Path, capsule_dir: Path, chain: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_capsule(capsule_dir, "srvi")
    real_rename = os.rename

    def rename(src: Any, dst: Any) -> None:
        if Path(dst) == capsule_dir / "srvi":
            raise OSError("disk gone")
        real_rename(src, dst)

    def bad_remove(c: Any, rid: str) -> None:
        raise RuntimeError("index down")

    with _serve_client(tmp_path, capsule_dir) as tc:
        with monkeypatch.context() as m:
            m.setattr(os, "rename", rename)
            m.setattr(capsule_index, "remove_run", bad_remove)
            first = tc.delete("/api/runs/srvi", headers=AUTH_HEADERS)
        assert first.status_code == 500, first.text
        tomb = capsule_delete.inconsistent_tombstones(capsule_dir, "srvi")[0]
        again = tc.delete("/api/runs/srvi", headers=AUTH_HEADERS)
        assert again.status_code == 409, again.text
        assert "delete_inconsistent_pending" in again.text and tomb.name in again.text
        assert str(tmp_path) not in again.text
        missing = tc.delete("/api/runs/nope", headers=AUTH_HEADERS)
        assert missing.status_code == 404


@pytest.mark.parametrize("bad", [".", "..", "", "a/b", "/abs", "x\x00y"])
def test_execute_delete_refuses_a_run_id_that_is_not_one_segment(
    capsule_dir: Path, bad: str
) -> None:
    """execute_delete only ever removes a direct child of the capsule directory."""
    _write_capsule(capsule_dir, "keep-me")
    with pytest.raises(capsule_delete.DeleteFailedError) as info:
        capsule_delete.execute_delete(capsule_dir, bad, None)
    assert info.value.code == "invalid_run_id"
    assert info.value.details == {"stage": "validate"}
    assert (capsule_dir / "keep-me" / "capsule.yaml").is_file()
    assert not (capsule_dir.parent / capsule_delete.TOMBSTONE_DIRNAME).exists()


# ------------------------------------------------- retention policy: deletion_mode
#
# The bug: the delete core never read retention-policy.yaml, so
# ``deletion_mode: prohibited`` -- enforced by ``nova capsule delete`` and the
# retention sweep -- did not stop DELETE /v0/capsules/{id}, bulk delete or serve's
# DELETE /api/runs/{id}, which the API reference describes as "subject to legal
# holds and retention policy". The routes have no registry for a capsule, so the
# check is registry-global, like holds, and fails closed on an unreadable policy.

_PROHIBITED = "registry: r\nretention_days: 1\ndeletion_mode: prohibited\n"
_DEFENSIBLE = "registry: r\nretention_days: 1\ndeletion_mode: defensible\n"


def _policy(root: Path, registry: str, body: str) -> Path:
    d = root / registry
    d.mkdir(parents=True, exist_ok=True)
    path = d / "retention-policy.yaml"
    path.write_text(body)
    return path


def test_core_no_policy_and_defensible_policy_allow_delete(capsule_dir: Path) -> None:
    _write_capsule(capsule_dir, "r1")
    capsule_delete.check_deletable(capsule_dir, "r1")  # no policy anywhere
    _policy(capsule_dir.parent / "registries", "r", _DEFENSIBLE)
    capsule_delete.check_deletable(capsule_dir, "r1")
    assert capsule_delete.prohibiting_policies(capsule_dir) == []


def test_core_prohibited_in_capsule_base_registry_refuses(capsule_dir: Path) -> None:
    _write_capsule(capsule_dir, "r1")
    path = _policy(capsule_dir.parent / "registries", "other", _PROHIBITED)
    with pytest.raises(capsule_delete.DeleteBlockedError) as err:
        capsule_delete.check_deletable(capsule_dir, "r1")
    assert err.value.code == "deletion_prohibited"
    assert err.value.details == {"policies": [str(path)], "count": 1}


def test_core_prohibited_in_canonical_home_registry_refuses(capsule_dir: Path) -> None:
    from novafabric.retention.holds import canonical_holds_root

    _write_capsule(capsule_dir, "r1")
    _policy(canonical_holds_root(), "r", _PROHIBITED)
    with pytest.raises(capsule_delete.DeleteBlockedError) as err:
        capsule_delete.check_deletable(capsule_dir, "r1")
    assert err.value.code == "deletion_prohibited"


@pytest.mark.parametrize(
    "make_entry",
    [
        pytest.param(lambda p: p.write_text("registry: [unclosed\n"), id="malformed-yaml"),
        pytest.param(lambda p: p.write_text("retention_days: 1\n"), id="missing-registry"),
        pytest.param(lambda p: p.write_text(""), id="empty"),
        pytest.param(lambda p: p.mkdir(), id="a-directory"),
        pytest.param(lambda p: p.symlink_to(p.parent / "gone.yaml"), id="dangling-link"),
        pytest.param(lambda p: p.write_text("[" * 5000), id="deeply-nested"),
    ],
)
def test_core_unreadable_policy_fails_closed(capsule_dir: Path, make_entry: Any) -> None:
    _write_capsule(capsule_dir, "r1")
    reg = capsule_dir.parent / "registries" / "r"
    reg.mkdir(parents=True)
    make_entry(reg / "retention-policy.yaml")
    with pytest.raises(capsule_delete.DeleteBlockedError) as err:
        capsule_delete.check_deletable(capsule_dir, "r1")
    assert err.value.code == "retention_policy_unavailable"
    assert err.value.details["policy"] == str(reg / "retention-policy.yaml")


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
def test_core_unlistable_registry_root_fails_closed(capsule_dir: Path) -> None:
    _write_capsule(capsule_dir, "r1")
    root = capsule_dir.parent / "registries"
    root.mkdir()
    root.chmod(0)
    try:
        with pytest.raises(capsule_delete.DeleteBlockedError) as err:
            capsule_delete.prohibiting_policies(capsule_dir)
    finally:
        root.chmod(0o755)
    assert err.value.code == "retention_policy_unavailable"


def test_core_a_file_among_registries_is_not_a_registry(capsule_dir: Path) -> None:
    root = capsule_dir.parent / "registries"
    root.mkdir()
    (root / "README").write_text("not a registry")
    assert capsule_delete.prohibiting_policies(capsule_dir) == []


def test_core_retention_policies_false_skips_the_check(capsule_dir: Path) -> None:
    _write_capsule(capsule_dir, "r1")
    _policy(capsule_dir.parent / "registries", "r", _PROHIBITED)
    capsule_delete.check_deletable(capsule_dir, "r1", retention_policies=False)


def test_core_hold_is_reported_before_prohibition(capsule_dir: Path) -> None:
    _write_capsule(capsule_dir, "r1")
    _policy(capsule_dir.parent / "registries", "r", _PROHIBITED)
    _add_hold(capsule_dir)
    with pytest.raises(capsule_delete.DeleteBlockedError) as err:
        capsule_delete.check_deletable(capsule_dir, "r1")
    assert err.value.code == "legal_hold_active"


def test_core_allow_sealed_never_overrides_prohibition(capsule_dir: Path) -> None:
    _write_capsule(capsule_dir, "r1")
    (capsule_dir / "r1" / ".seal").mkdir()
    _policy(capsule_dir.parent / "registries", "r", _PROHIBITED)
    with pytest.raises(capsule_delete.DeleteBlockedError) as err:
        capsule_delete.check_deletable(capsule_dir, "r1", allow_sealed=True)
    assert err.value.code == "deletion_prohibited"


def test_v0_delete_refused_by_prohibiting_policy(
    client: TestClient, store: SQLiteMetadataStore, capsule_dir: Path, db_path: Path, chain: Path
) -> None:
    rid = _seed(client, store, capsule_dir)
    _policy(capsule_dir.parent / "registries", "r", _PROHIBITED)

    resp = client.delete(f"/v0/capsules/{rid}")

    assert resp.status_code == 409, resp.text
    assert resp.json()["error"]["code"] == "deletion_prohibited"
    assert (capsule_dir / rid / "capsule.yaml").exists()
    assert _cache_count(db_path, rid) == 1 and _store_rows(store) == 1
    assert _event_types(chain) == ["run.index_delete_refused"]


def test_v0_delete_refused_by_unreadable_policy(
    client: TestClient, store: SQLiteMetadataStore, capsule_dir: Path
) -> None:
    rid = _seed(client, store, capsule_dir)
    _policy(capsule_dir.parent / "registries", "r", "registry: [unclosed\n")

    resp = client.delete(f"/v0/capsules/{rid}")

    assert resp.status_code == 409, resp.text
    assert resp.json()["error"]["code"] == "retention_policy_unavailable"
    assert (capsule_dir / rid / "capsule.yaml").exists()


def test_bulk_delete_prohibiting_policy_holds_every_item(
    client: TestClient, store: SQLiteMetadataStore, capsule_dir: Path
) -> None:
    ids = [_seed(client, store, capsule_dir) for _ in range(2)]
    _policy(capsule_dir.parent / "registries", "r", _PROHIBITED)

    resp = client.post("/v0/capsules/bulk-delete", json={"run_ids": ids})

    assert resp.status_code == 200
    body = resp.json()
    assert body["summary"]["held"] == 2 and body["summary"]["deleted"] == 0
    assert {r["code"] for r in body["results"]} == {"deletion_prohibited"}
    assert all((capsule_dir / i / "capsule.yaml").exists() for i in ids)


def test_serve_delete_refused_by_prohibiting_policy_even_with_force(
    tmp_path: Path, capsule_dir: Path, chain: Path
) -> None:
    _write_capsule(capsule_dir, "srv-p")
    _policy(capsule_dir.parent / "registries", "r", _PROHIBITED)
    with _serve_client(tmp_path, capsule_dir) as tc:
        r = tc.delete("/api/runs/srv-p", params={"force": "true"}, headers=AUTH_HEADERS)
    assert r.status_code == 409, r.text
    assert "deletion_prohibited" in r.text
    assert (capsule_dir / "srv-p").is_dir()
    assert _event_types(chain) == ["run.index_delete_refused"]


def test_cli_delete_cannot_sidestep_a_prohibition_by_naming_another_registry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`--registry` is a free string and a capsule has no registry, so a prohibition in
    registry b also refuses `nova capsule delete --registry a` (registry-global, like holds)."""
    from typer.testing import CliRunner

    from novafabric.cli.main import app as cli_app

    home = tmp_path / "home"
    capsules = home / "capsules"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    _policy(home / "registries", "b", _PROHIBITED.replace("registry: r", "registry: b"))
    runner = CliRunner()

    _write_capsule(capsules, "cli-1")
    res = runner.invoke(cli_app, ["capsule", "delete", "cli-1", "--registry", "a"])
    assert res.exit_code == 1, res.output
    assert "deletion_prohibited" in res.output
    assert (capsules / "cli-1").is_dir()

    _write_capsule(capsules, "cli-2")
    res = runner.invoke(cli_app, ["capsule", "delete", "cli-2", "--registry", "b"])
    assert res.exit_code == 1, res.output
    assert "prohibited" in res.output
    assert (capsules / "cli-2").is_dir()


# ------------------------------------------------------------ finishing a killed delete


def _kill_delete(capsule_dir: Path, rid: str) -> tuple[Path, Path]:
    """What a process killed mid-delete leaves: the tombstone and its unlocked marker."""
    tomb_dir = capsule_dir.parent / capsule_delete.TOMBSTONE_DIRNAME
    tomb_dir.mkdir(exist_ok=True)
    tomb = tomb_dir / f"{rid}.{int(time.time()) - 7200}.deadbeef"
    marker = tomb.with_name(tomb.name + capsule_delete.UNFINISHED_SUFFIX)
    marker.touch()
    os.rename(capsule_dir / rid, tomb)
    return tomb, marker


def test_delete_finishes_a_killed_delete(
    client: TestClient, store: SQLiteMetadataStore, capsule_dir: Path
) -> None:
    rid = _seed(client, store, capsule_dir)
    tomb, marker = _kill_delete(capsule_dir, rid)

    resp = client.delete(f"/v0/capsules/{rid}")

    assert resp.status_code == 200, resp.text
    assert not tomb.exists() and not marker.exists()
    assert not (capsule_dir / rid).exists()
    assert _store_rows(store) == 0


@pytest.mark.parametrize("code", ["legal_hold_active", "sealed_capsule"])
def test_a_refused_retry_of_a_killed_delete_changes_nothing(
    client: TestClient, store: SQLiteMetadataStore, capsule_dir: Path, code: str
) -> None:
    rid = _seed(client, store, capsule_dir)
    if code == "sealed_capsule":
        (capsule_dir / rid / ".seal").mkdir()
    else:
        _add_hold(capsule_dir)
    tomb, marker = _kill_delete(capsule_dir, rid)

    resp = client.delete(f"/v0/capsules/{rid}")

    assert resp.status_code == 409, resp.text
    assert resp.json()["error"]["code"] == code
    assert (tomb / "capsule.yaml").exists() and marker.exists()
    assert not (capsule_dir / rid).exists()
    assert _store_rows(store) == 1


def test_delete_leaves_a_running_delete_alone(
    client: TestClient, store: SQLiteMetadataStore, capsule_dir: Path
) -> None:
    fcntl = pytest.importorskip("fcntl")
    rid = _seed(client, store, capsule_dir)
    tomb, marker = _kill_delete(capsule_dir, rid)
    fd = os.open(marker, os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)  # the deleting process is still alive
        resp = client.delete(f"/v0/capsules/{rid}")
    finally:
        os.close(fd)

    assert resp.status_code == 404, resp.text
    assert tomb.is_dir() and marker.exists()


# ------------------------------------- retention window and killed deletes on every route

# _write_capsule dates a capsule 2026-04-15: long past one day, well inside this.
_WINDOW = "registry: r\nretention_days: 100000\n"
_REFUSALS = ["legal_hold_active", "sealed_capsule", "retention_window_active"]


def _protect(capsule_dir: Path, rid: str, code: str) -> None:
    if code == "legal_hold_active":
        _add_hold(capsule_dir)
    elif code == "sealed_capsule":
        (capsule_dir / rid / ".seal").mkdir()
    else:
        _policy(capsule_dir.parent / "registries", "r", _WINDOW)


def test_core_retention_window(capsule_dir: Path) -> None:
    _write_capsule(capsule_dir, "r1")
    path = _policy(capsule_dir.parent / "registries", "r", _WINDOW)
    with pytest.raises(capsule_delete.DeleteBlockedError) as err:
        capsule_delete.check_deletable(capsule_dir, "r1")
    assert err.value.code == "retention_window_active"
    assert err.value.details["policies"] == [str(path)]
    capsule_delete.check_deletable(capsule_dir, "r1", retention_window=False)
    path.write_text(_DEFENSIBLE)
    capsule_delete.check_deletable(capsule_dir, "r1")


def test_core_retention_window_refuses_an_unknown_age(capsule_dir: Path) -> None:
    cdir = _write_capsule(capsule_dir, "r1")
    (cdir / "capsule.yaml").write_text("run_id: r1\n")  # no created_at
    _policy(capsule_dir.parent / "registries", "r", _DEFENSIBLE)
    with pytest.raises(capsule_delete.DeleteBlockedError) as err:
        capsule_delete.check_deletable(capsule_dir, "r1")
    assert err.value.code == "retention_window_active"


def test_v0_delete_refused_inside_the_retention_window(
    client: TestClient, store: SQLiteMetadataStore, capsule_dir: Path
) -> None:
    rid = _seed(client, store, capsule_dir)
    _protect(capsule_dir, rid, "retention_window_active")

    resp = client.delete(f"/v0/capsules/{rid}")

    assert resp.status_code == 409, resp.text
    assert resp.json()["error"]["code"] == "retention_window_active"
    assert str(capsule_dir.parent) not in resp.text
    assert (capsule_dir / rid / "capsule.yaml").exists() and _store_rows(store) == 1


@pytest.mark.parametrize("code", _REFUSALS)
def test_bulk_delete_refusals_keep_the_capsule(
    client: TestClient, store: SQLiteMetadataStore, capsule_dir: Path, code: str
) -> None:
    rid = _seed(client, store, capsule_dir)
    _protect(capsule_dir, rid, code)

    body = client.post("/v0/capsules/bulk-delete", json={"run_ids": [rid]}).json()

    assert body["results"] == [{"run_id": rid, "outcome": "held", "code": code}]
    assert (capsule_dir / rid / "capsule.yaml").exists() and _store_rows(store) == 1


def test_bulk_delete_finishes_a_killed_delete(
    client: TestClient, store: SQLiteMetadataStore, capsule_dir: Path
) -> None:
    rid = _seed(client, store, capsule_dir)
    tomb, marker = _kill_delete(capsule_dir, rid)

    dry = client.post("/v0/capsules/bulk-delete", json={"run_ids": [rid], "dry_run": True})
    assert dry.json()["summary"]["deleted"] == 1, dry.text
    assert (tomb / "capsule.yaml").exists() and marker.exists()
    assert not (capsule_dir / rid).exists() and _store_rows(store) == 1

    body = client.post("/v0/capsules/bulk-delete", json={"run_ids": [rid]}).json()

    assert body["summary"]["deleted"] == 1, body
    assert not tomb.exists() and not marker.exists()
    assert not (capsule_dir / rid).exists() and _store_rows(store) == 0


@pytest.mark.parametrize("code", _REFUSALS)
def test_a_refused_bulk_retry_of_a_killed_delete_changes_nothing(
    client: TestClient, store: SQLiteMetadataStore, capsule_dir: Path, code: str
) -> None:
    rid = _seed(client, store, capsule_dir)
    _protect(capsule_dir, rid, code)
    tomb, marker = _kill_delete(capsule_dir, rid)

    body = client.post("/v0/capsules/bulk-delete", json={"run_ids": [rid]}).json()

    assert body["results"] == [{"run_id": rid, "outcome": "held", "code": code}]
    assert (tomb / "capsule.yaml").exists() and marker.exists()
    assert not (capsule_dir / rid).exists() and _store_rows(store) == 1


def test_serve_delete_finishes_a_killed_delete(
    tmp_path: Path, capsule_dir: Path, chain: Path
) -> None:
    _write_capsule(capsule_dir, "srv-k")
    tomb, marker = _kill_delete(capsule_dir, "srv-k")
    with _serve_client(tmp_path, capsule_dir) as tc:
        r = tc.delete("/api/runs/srv-k", headers=AUTH_HEADERS)
    assert r.status_code == 200, r.text
    assert not tomb.exists() and not marker.exists()
    assert not (capsule_dir / "srv-k").exists()


@pytest.mark.parametrize("code", _REFUSALS)
@pytest.mark.parametrize("killed", [False, True])
def test_serve_delete_refusals_change_nothing(
    tmp_path: Path, capsule_dir: Path, chain: Path, code: str, killed: bool
) -> None:
    _write_capsule(capsule_dir, "srv-r")
    _protect(capsule_dir, "srv-r", code)
    where = _kill_delete(capsule_dir, "srv-r")[0] if killed else capsule_dir / "srv-r"
    with _serve_client(tmp_path, capsule_dir) as tc:
        r = tc.delete("/api/runs/srv-r", headers=AUTH_HEADERS)
    assert r.status_code == 409, r.text
    assert code in r.text
    assert (where / "capsule.yaml").exists()
    assert (capsule_dir / "srv-r").exists() is not killed


def test_serve_delete_force_skips_only_the_retention_window(
    tmp_path: Path, capsule_dir: Path, chain: Path
) -> None:
    _write_capsule(capsule_dir, "srv-f")
    _protect(capsule_dir, "srv-f", "retention_window_active")
    with _serve_client(tmp_path, capsule_dir) as tc:
        r = tc.delete("/api/runs/srv-f", params={"force": "true"}, headers=AUTH_HEADERS)
    assert r.status_code == 200, r.text
    assert not (capsule_dir / "srv-f").exists()


def test_core_window_is_the_longest_and_names_its_registry(capsule_dir: Path) -> None:
    _write_capsule(capsule_dir, "r1")
    root = capsule_dir.parent / "registries"
    _policy(root, "a", _DEFENSIBLE)
    _policy(root, "b", _WINDOW)
    with pytest.raises(capsule_delete.DeleteBlockedError) as err:
        capsule_delete.check_deletable(capsule_dir, "r1")
    assert err.value.details["registry"] == "b"
    assert "registry 'b'" in str(err.value)


@pytest.mark.parametrize(
    "line",
    ["", "created_at: garbage\n", "created_at: 12\n", "created_at: 2999-01-01T00:00:00Z\n"],
)
def test_core_an_unmeasurable_age_keeps_the_capsule(capsule_dir: Path, line: str) -> None:
    cdir = _write_capsule(capsule_dir, "r1")
    (cdir / "capsule.yaml").write_text("run_id: r1\n" + line)
    _policy(capsule_dir.parent / "registries", "r", _DEFENSIBLE)  # one day
    with pytest.raises(capsule_delete.DeleteBlockedError) as err:
        capsule_delete.check_deletable(capsule_dir, "r1")
    assert err.value.code == "retention_window_active"


def test_cli_delete_cannot_shorten_the_window_by_naming_another_registry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner

    from novafabric.cli.main import app as cli_app

    home = tmp_path / "home"
    capsules = home / "capsules"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    _policy(home / "registries", "a", _DEFENSIBLE)
    _policy(home / "registries", "b", _WINDOW)
    _write_capsule(capsules, "cli-w")
    args = ["capsule", "delete", "cli-w", "--registry", "a", "--age-days", "400"]
    runner = CliRunner()

    res = runner.invoke(cli_app, args, env={"COLUMNS": "400"})
    assert res.exit_code == 1, res.output
    assert "registry 'b'" in res.output
    assert (capsules / "cli-w").is_dir()

    res = runner.invoke(cli_app, [*args, "--force"])
    assert res.exit_code == 0, res.output
    assert not (capsules / "cli-w").exists()
