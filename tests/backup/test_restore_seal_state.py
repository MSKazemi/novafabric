"""A restore with keys leaves a home that seals, or says why it will not."""

from __future__ import annotations

import shutil
import sqlite3
import stat
from pathlib import Path

import pytest

from novafabric.audit import AuditEventType, AuditLog
from novafabric.backup import create_backup, restore_backup
from novafabric.backup.create import BackupCreateResult
from novafabric.backup.models import BackupMember, RestoreResult
from novafabric.backup.seal_restore import PackedSealConfig, key_destinations
from novafabric.registry.store import get_connection, init_schema


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr("novafabric.backup.create.load_signing_profile", lambda: None)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit" / "audit.jsonl"))
    conn = get_connection(home / "registry.db")
    init_schema(conn)
    conn.close()
    return home


def _file(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _configure(home: Path) -> tuple[Path, Path]:
    key = _file(home / "keys" / "novaseal" / "signing.key.pem", "the-key")
    cert = _file(home / "keys" / "novaseal" / "signing.crt.pem", "the-cert")
    _file(home / "novaseal.yaml", f"profile: local\nkey_path: {key}\ncert_path: {cert}\n")
    return key, cert


def _create(home: Path) -> BackupCreateResult:
    return create_backup(
        home.parent / "set.tar.gz",
        home=home,
        include_keys=True,
        keyring_dir=home.parent / "no-keyring",
    )


def _restore(archive: Path, target: Path, **kw: bool) -> RestoreResult:
    return restore_backup(
        archive,
        home=target,
        restore_keys=True,
        keyring_dir=target.parent / "ring",
        **kw,
    )


def _step(result: RestoreResult, name: str) -> tuple[bool, str]:
    [step] = [s for s in result.steps if s.name == name]
    return step.ok, step.detail


def test_keys_go_back_where_the_configuration_names_them(home: Path) -> None:
    key, cert = _configure(home)
    archive = _create(home).archive_path
    shutil.rmtree(home)

    result = _restore(archive, home)

    assert result.ok, [s for s in result.steps if not s.ok]
    assert key.read_text() == "the-key" and cert.read_text() == "the-cert"
    assert stat.S_IMODE(key.stat().st_mode) == 0o600
    assert stat.S_IMODE(key.parent.stat().st_mode) == 0o700
    assert _step(result, "seal-config")[0]


def test_force_moves_a_newer_key_aside(home: Path) -> None:
    key, _ = _configure(home)
    archive = _create(home).archive_path
    key.write_text("rotated-since")

    result = _restore(archive, home, force=True)

    assert result.ok, [s for s in result.steps if not s.ok]
    assert key.read_text() == "the-key"
    aside = Path(result.moved_aside or "") / "external" / "seal-config" / key.name
    assert aside.read_text() == "rotated-since"


def test_another_home_is_told_that_the_configuration_misses_its_keys(home: Path) -> None:
    key, _ = _configure(home)
    archive = _create(home).archive_path
    shutil.rmtree(home)
    target = home.parent / "other"

    result = _restore(archive, target)

    assert result.ok is False
    ok, detail = _step(result, "seal-config")
    assert not ok and str(key) in detail and str(target / key.name) in detail
    assert not key.exists()  # nothing is written outside the target home


def test_a_key_outside_the_home_that_is_gone_is_reported(home: Path) -> None:
    key = _file(home.parent / "etc" / "k.pem", "the-key")
    cert = _file(home.parent / "etc" / "c.pem", "the-cert")
    _file(home / "novaseal.yaml", f"profile: local\nkey_path: {key}\ncert_path: {cert}\n")
    archive = _create(home).archive_path
    key.unlink()

    result = _restore(archive, home, force=True)

    ok, detail = _step(result, "seal-config")
    assert not ok and str(key) in detail
    assert not key.exists()


def test_without_restore_keys_nothing_is_checked(home: Path) -> None:
    _configure(home)
    archive = _create(home).archive_path

    result = restore_backup(archive, home=home.parent / "other")

    assert result.ok, [s for s in result.steps if not s.ok]
    assert "seal-config" not in [s.name for s in result.steps]


@pytest.mark.parametrize("force", [False, True], ids=["new-home", "force"])
def test_the_restored_audit_log_is_private(home: Path, force: bool) -> None:
    log = home.parent / "audit" / "audit.jsonl"
    AuditLog(log).append(
        event_type=AuditEventType.ERASURE_REQUEST, actor="t", resource_id="r", details={}
    )
    archive = create_backup(home.parent / "set.tar.gz", home=home).archive_path
    if not force:
        log.unlink()

    restore_backup(archive, home=home if force else home.parent / "other", force=force)

    assert stat.S_IMODE(log.stat().st_mode) == 0o600


def _log(path: Path) -> Path:
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE t (a)")
    conn.commit()
    conn.close()
    return path


def test_an_earlier_seal_log_left_out_is_named_by_backup_and_restore(home: Path) -> None:
    old = _log(home.parent / "old-log.db")
    _file(home / "novaseal.yaml", f"previous_merkle_dbs:\n  - {old}\n")

    created = create_backup(home.parent / "set.tar.gz", home=home)
    result = restore_backup(created.archive_path, home=home.parent / "other")

    [row] = [c for c in created.manifest.coverage if c.component == "seal-previous-logs"]
    assert row.status == "skipped" and str(old) in (row.detail or "")
    assert any(str(old) in notice for notice in result.notices)


def test_an_earlier_log_that_is_in_the_set_is_not_named(home: Path) -> None:
    packed = _log(home / "novaseal-merkle.db")
    _file(home / "novaseal.yaml", f"previous_merkle_dbs:\n  - {packed}\n")

    created = create_backup(home.parent / "set.tar.gz", home=home)

    assert "seal-previous-logs" not in [c.component for c in created.manifest.coverage]


def test_a_postgres_earlier_log_is_named_without_its_dsn(home: Path) -> None:
    _file(home / "novaseal.yaml", "previous_merkle_dbs:\n  - postgresql://u:not-real@h/db\n")

    created = create_backup(home.parent / "set.tar.gz", home=home)

    [row] = [c for c in created.manifest.coverage if c.component == "seal-previous-logs"]
    assert "a Postgres log" in (row.detail or "") and "not-real" not in (row.detail or "")


def _packed(named: str) -> tuple[PackedSealConfig, BackupMember]:
    member = BackupMember.model_construct(path="seal-config/k.pem", origin="seal-config")
    config = BackupMember.model_construct(path="seal-config/novaseal.yaml", origin="seal-config")
    return PackedSealConfig(config, {"key_path": (Path(named), member)}, None), member


def test_a_key_path_through_a_folder_outside_the_home_is_resolved(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    seal, member = _packed(f"{outside}/made/../../home/keys/k.pem")

    found = key_destinations(seal, home, set())

    assert found == {member.path: home.resolve() / "keys" / "k.pem"}
    assert not (outside / "made").exists()
