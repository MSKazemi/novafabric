"""``--include-keys`` carries what the seal configuration names, or says what it does not."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from novafabric.backup.create import BackupCreateResult, create_backup
from novafabric.backup.models import CoverageEntry
from novafabric.backup.restore import restore_backup
from novafabric.backup.verify import verify_backup
from novafabric.registry.store import get_connection, init_schema


def _home(path: Path) -> Path:
    path.mkdir(parents=True)
    conn = get_connection(path / "registry.db")
    init_schema(conn)
    conn.close()
    return path


def _file(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _config(path: Path, key: Path, cert: Path, **extra: Path) -> Path:
    lines = ["profile: local", f"key_path: {key}", f"cert_path: {cert}"]
    lines += [f"{name}: {value}" for name, value in extra.items()]
    return _file(path, "\n".join(lines) + "\n")


def _create(tmp_path: Path, home: Path, **kw: object) -> BackupCreateResult:
    return create_backup(
        tmp_path / "set.tar.gz",
        home=home,
        include_keys=True,
        keyring_dir=tmp_path / "no-keyring",
        audit_log_path=tmp_path / "no-audit.jsonl",
        **kw,  # type: ignore[arg-type]
    )


def _row(result: BackupCreateResult, component: str) -> CoverageEntry:
    [row] = [c for c in result.manifest.coverage if c.component == component]
    return row


def test_key_and_certificate_with_one_file_name_both_travel(tmp_path: Path) -> None:
    home = _home(tmp_path / "home")
    key = _file(tmp_path / "private" / "seal.pem", "the-key")
    cert = _file(tmp_path / "certs" / "seal.pem", "the-cert")
    _config(home / "novaseal.yaml", key, cert)

    result = _create(tmp_path, home)

    assert verify_backup(result.archive_path).ok
    assert "cert_path-seal.pem" in (_row(result, "keys").detail or "")
    target = tmp_path / "restored"
    restore_backup(
        result.archive_path,
        home=target,
        restore_keys=True,
        audit_log_path=tmp_path / "dst-audit.jsonl",
    )
    assert (target / "seal.pem").read_text(encoding="utf-8") == "the-key"
    assert (target / "cert_path-seal.pem").read_text(encoding="utf-8") == "the-cert"


def test_one_combined_pem_is_packed_once(tmp_path: Path) -> None:
    home = _home(tmp_path / "home")
    pem = _file(tmp_path / "seal.pem", "both")
    _config(home / "novaseal.yaml", pem, pem)

    result = _create(tmp_path, home)

    paths = [m.path for m in result.manifest.members if m.kind == "key_material"]
    assert paths.count("external/seal-config/seal.pem") == 1
    assert verify_backup(result.archive_path).ok


def test_a_configured_key_that_is_missing_is_named(tmp_path: Path) -> None:
    home = _home(tmp_path / "home")
    _config(home / "novaseal.yaml", tmp_path / "gone-key.pem", tmp_path / "gone-cert.pem")

    row = _row(_create(tmp_path, home), "keys")

    assert row.status == "skipped"
    assert "gone-key.pem" in (row.detail or "")
    assert "gone-cert.pem" in (row.detail or "")


def test_the_evidence_signing_key_left_behind_is_named(tmp_path: Path) -> None:
    home = _home(tmp_path / "home")
    _config(home / "novaseal.yaml", _file(tmp_path / "k.pem", "k"), _file(tmp_path / "c.pem", "c"))
    _file(home / "keys" / "signing_key.pem", "evidence-key")

    row = _row(_create(tmp_path, home), "keys")

    assert row.status == "included"
    assert "signing_key.pem" in (row.detail or "")


def test_the_seal_config_named_by_the_environment_is_backed_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _home(tmp_path / "home")
    etc = tmp_path / "etc"
    key = _file(etc / "k.pem", "k")
    cert = _file(etc / "c.pem", "c")
    conn = sqlite3.connect(etc / "log.db")
    conn.execute("CREATE TABLE t (a)")
    conn.commit()
    conn.close()
    config = _config(etc / "novaseal.yaml", key, cert, merkle_db=etc / "log.db")
    monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", str(config))

    result = _create(tmp_path, home)

    paths = {m.path for m in result.manifest.members}
    assert "novaseal-merkle.db" in paths
    assert {"external/seal-config/k.pem", "external/seal-config/c.pem"} <= paths
    assert _row(result, "seal-merkle").status == "included"


def test_a_missing_environment_seal_config_is_not_reported_as_no_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _home(tmp_path / "home")
    monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", str(tmp_path / "nowhere.yaml"))

    result = _create(tmp_path, home)

    assert _row(result, "seal-merkle").status == "skipped"
    assert "nowhere.yaml" in (_row(result, "keys").detail or "")


def test_a_configured_log_elsewhere_is_named_when_the_home_copy_is_packed(
    tmp_path: Path,
) -> None:
    home = _home(tmp_path / "home")
    for db in (home / "novaseal-merkle.db", tmp_path / "live-log.db"):
        conn = sqlite3.connect(db)
        conn.execute("CREATE TABLE t (a)")
        conn.commit()
        conn.close()
    _file(home / "novaseal.yaml", f"merkle_db: {tmp_path / 'live-log.db'}\n")

    row = _row(_create(tmp_path, home), "seal-merkle")

    assert row.status == "included"
    assert "live-log.db" in (row.detail or "")


def test_include_keys_on_a_manifest_only_set_says_it_has_none(tmp_path: Path) -> None:
    from novafabric.object_capsule_store.backend_router import InMemoryWormAdapter

    home = _home(tmp_path / "home")
    result = create_backup(
        tmp_path / "set.tar.gz",
        home=home,
        profile="manifest",
        include_keys=True,
        adapter=InMemoryWormAdapter(),
    )

    row = _row(result, "keys")
    assert row.status == "excluded"
    assert "--include-keys" in (row.detail or "")
    assert result.manifest.includes_keys is False


def test_the_name_record_beside_a_key_travels_with_it(tmp_path: Path) -> None:
    home = _home(tmp_path / "home")
    keyring = tmp_path / "keyring"
    _file(keyring / "team_a.pem", "the-key")
    _file(keyring / "team_a.identity", "team/a\n")

    result = create_backup(
        tmp_path / "set.tar.gz",
        home=home,
        include_keys=True,
        keyring_dir=keyring,
        audit_log_path=tmp_path / "no-audit.jsonl",
    )

    assert verify_backup(result.archive_path).ok
    restored = tmp_path / "restored-keyring"
    restore_backup(
        result.archive_path,
        home=tmp_path / "restored",
        restore_keys=True,
        keyring_dir=restored,
        audit_log_path=tmp_path / "dst-audit.jsonl",
    )
    assert (restored / "team_a.pem").read_text(encoding="utf-8") == "the-key"
    assert (restored / "team_a.identity").read_text(encoding="utf-8") == "team/a\n"

