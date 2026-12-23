"""The legacy hold roots beside the store are found however the store path is written."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from novafabric.backup import create_backup, restore_backup
from novafabric.backup.restore import _active_hold_ids
from novafabric.pii.dek import DEKStore
from novafabric.pii.erasure_audit import audit_erasure
from novafabric.registry.store import get_connection, init_schema
from novafabric.retention.holds import active_hold_ids, capsule_base_holds_roots
from novafabric.serve.app import create_app


@pytest.mark.parametrize("written", [".", "sub/.."])
def test_the_root_beside_the_store_is_found_from_inside_it(
    written: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = tmp_path / "capsules"
    (store / "sub").mkdir(parents=True)
    monkeypatch.chdir(store)

    roots = capsule_base_holds_roots(Path(written))

    assert Path.cwd().parent / "registries" in roots
    # Where the same spelling put a hold before: it must still be searched.
    assert Path(written).parent / "registries" in roots


@pytest.mark.parametrize("written", ["link/../capsules", "in/.."])
def test_a_link_before_dot_dot_is_searched_where_the_filesystem_goes(
    written: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = tmp_path / "real"
    (real / "capsules" / "inner").mkdir(parents=True)
    (real / "other").mkdir()
    work = tmp_path / "work"
    work.mkdir()
    (work / "link").symlink_to(real / "other")
    (work / "in").symlink_to(real / "capsules" / "inner")
    monkeypatch.chdir(work)

    assert real.resolve() / "registries" in capsule_base_holds_roots(Path(written))


def _hold(root: Path, hold_id: str) -> None:
    (root / "reg").mkdir(parents=True)
    record = {"hold_id": hold_id, "registry": "reg", "released_at": None}
    (root / "reg" / "holds.jsonl").write_text(json.dumps(record) + "\n")


def test_a_store_link_whose_storage_is_away_counts_as_held(tmp_path, monkeypatch):
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "srv").mkdir()
    store = tmp_path / "srv" / "capsules"
    store.symlink_to(tmp_path / "away" / "capsules")

    assert active_hold_ids(extra_roots=capsule_base_holds_roots(store))
    assert active_hold_ids("reg", extra_roots=capsule_base_holds_roots(store))


def test_a_capsule_named_registries_is_not_a_hold_location(tmp_path, monkeypatch):
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    store = tmp_path / "data" / "capsules"
    _hold(store / "registries", "hold-from-capsule-content")

    assert active_hold_ids(extra_roots=capsule_base_holds_roots(store)) == []


def test_restore_honours_a_hold_beside_a_store_outside_the_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(tmp_path / "data" / "capsules"))
    _hold(tmp_path / "data" / "registries", "hold-deployed")
    _hold(tmp_path / "other" / "registries", "hold-target")

    assert _active_hold_ids(home) == ["hold-deployed"]
    assert sorted(_active_hold_ids(home, tmp_path / "other" / "capsules")) == [
        "hold-deployed",
        "hold-target",
    ]


def test_a_registry_is_read_when_is_dir_cannot_tell(tmp_path, monkeypatch):
    """Python 3.14 answers False from ``is_dir`` for an entry it cannot examine."""
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    _hold(tmp_path / "home" / "registries", "hold-home")
    real_is_dir = Path.is_dir
    monkeypatch.setattr(
        Path, "is_dir", lambda self: self.name != "reg" and real_is_dir(self)
    )

    assert active_hold_ids() == ["hold-home"]


@pytest.mark.parametrize("away", [False, True])
def test_restore_keeps_a_held_key_when_it_moves_the_store_link_aside(
    away: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("novafabric.backup.create.load_signing_profile", lambda: None)
    (home / "capsules" / "run1").mkdir(parents=True)
    (home / "capsules" / "run1" / "capsule.yaml").write_text("run_id: run1\n")
    connection = get_connection(home / "registry.db")
    init_schema(connection)
    connection.close()
    deks = DEKStore(home / "dek.db")
    deks.get_or_create_dek("subj")
    deks.close()
    backup = create_backup(tmp_path / "set.tar.gz", home=home)
    deks = DEKStore(home / "dek.db")
    receipt = deks.erase_subject("subj", [], retention_months=0)
    deks.close()
    audit_erasure("subj", receipt, actor="test", via="nova pii erase")
    disk = tmp_path / "mnt" / "x"
    disk.mkdir(parents=True)
    (home / "capsules").rename(disk / "capsules")
    (home / "capsules").symlink_to(disk / "capsules")
    _hold(disk / "registries", "hold-beside-target")
    if away:
        (tmp_path / "mnt").rename(tmp_path / "mnt-away")

    result = restore_backup(backup.archive_path, home=home, force=True)

    step = next(s for s in result.steps if s.name == "crypto-shred-replay")
    assert not step.ok, step.detail
    with sqlite3.connect(home / "dek.db") as db:
        assert db.execute("select count(*) from data_subject_deks").fetchone()[0] == 1


def test_serve_refuses_erasure_when_the_store_goes_away_while_it_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.chdir(tmp_path)
    disk = tmp_path / "mnt" / "x"
    (disk / "capsules").mkdir(parents=True)
    (tmp_path / "srv").mkdir()
    store = tmp_path / "srv" / "capsules"
    store.symlink_to(disk / "capsules")
    _hold(disk / "registries", "hold-on-disk")
    deks = DEKStore(home / "dek.db")
    deks.get_or_create_dek("subj")
    deks.close()
    app = create_app(
        token="t",
        capsule_dir=store.resolve(),  # as ``nova serve`` passes it
        hold_store=store,
        db_path=home / "registry.db",
    )
    client = TestClient(app, base_url="http://127.0.0.1")
    (tmp_path / "mnt").rename(tmp_path / "mnt-away")

    response = client.post(
        "/api/compliance/pii/erase",
        headers={"Authorization": "Bearer t"},
        json={"subject_id": "subj", "retention_months": 0},
    )

    assert response.status_code == 409, response.text
    with sqlite3.connect(home / "dek.db") as db:
        assert db.execute("select count(*) from data_subject_deks").fetchone()[0] == 1
