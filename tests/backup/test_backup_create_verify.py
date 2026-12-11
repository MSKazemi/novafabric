"""ADR-0181 first slice: nova backup create/verify (local profile).

Covers: round-trip create → verify; tamper detection; the normative key-material
deny-filter; live-writer safety via the SQLite online-backup API; unsigned
honesty fields; DSSE signing when a local NovaSeal profile is configured; and
CLI smoke for both commands.
"""

from __future__ import annotations

import datetime
import json
import os
import sqlite3
import tarfile
from pathlib import Path
from typing import Callable

import pytest
from _help_assert import assert_flag_in_help, strip_ansi
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from typer.testing import CliRunner

from novafabric.backup import (
    BackupCreateError,
    create_backup,
    verify_backup,
)
from novafabric.backup.create import is_denied
from novafabric.cli.main import app

runner = CliRunner()

SECRET = "sk-ant-api03-abcdefghijklmnopqrstuvwxyz012345"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture()
def _no_signing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Force the honest-unsigned path regardless of the dev machine's config."""
    monkeypatch.setattr("novafabric.backup.create.load_signing_profile", lambda: None)


@pytest.fixture()
def home(tmp_path: Path) -> Path:
    """A populated local NovaFabric home, including material that must be excluded."""
    home = tmp_path / "nova-home"
    (home / "capsules" / "run-001").mkdir(parents=True)
    (home / "runs" / "run-002").mkdir(parents=True)
    (home / "keys").mkdir()

    conn = sqlite3.connect(home / "registry.db")
    conn.executescript(
        """
        CREATE TABLE schema_version (version INTEGER PRIMARY KEY);
        INSERT INTO schema_version VALUES (1);
        CREATE TABLE assets (name TEXT);
        INSERT INTO assets VALUES ('asset-a');
        """
    )
    conn.commit()
    conn.close()

    (home / "capsules" / "run-001" / "capsule.yaml").write_text("run_id: run-001\n")
    (home / "capsules" / "run-001" / "trace.jsonl").write_text('{"event": 1}\n')
    (home / "runs" / "run-002" / "capsule.yaml").write_text("run_id: run-002\n")
    (home / "config.yaml").write_text(f"api_key: {SECRET}\nregion: eu\n")

    # Material the deny-filter must keep out of any set.
    (home / "keys" / "ed25519.pem").write_bytes(b"-----BEGIN PRIVATE KEY-----FAKE")
    (home / ".serve-token").write_text("token-value")
    (home / "capsules" / "run-001" / "stray.key").write_bytes(b"stray key material")
    return home


@pytest.fixture()
def novaseal_local(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A configured local NovaSeal profile (key + self-signed cert + yaml)."""
    key = ec.generate_private_key(ec.SECP256R1())
    key_path = tmp_path / "seal-material" / "seal.pem"
    key_path.parent.mkdir()
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Backup-Test")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + datetime.timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    cert_path = key_path.parent / "seal.crt"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))

    cfg = tmp_path / "novaseal.yaml"
    cfg.write_text(
        f"profile: local\nkey_path: {key_path}\ncert_path: {cert_path}\n"
        f"merkle_db: {tmp_path / 'merkle.db'}\n"
    )
    monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", str(cfg))
    return cfg


def _tamper(archive: Path, mutate: Callable[[Path], None]) -> Path:
    """Unpack → mutate → repack, preserving member order/names."""
    workdir = archive.parent / f"{archive.stem}-tamper"
    names: list[str] = []
    with tarfile.open(archive, "r:gz") as tar:
        names = [m.name for m in tar.getmembers() if m.isfile()]
        tar.extractall(workdir, filter="data")
    mutate(workdir)
    tampered = archive.with_name("tampered.tar.gz")
    with tarfile.open(tampered, "w:gz") as tar:
        for name in names:
            tar.add(workdir / name, arcname=name)
    return tampered


# ---------------------------------------------------------------------------
# Round-trip + manifest contents
# ---------------------------------------------------------------------------

def test_round_trip_create_then_verify_ok(home: Path, tmp_path: Path, _no_signing: None) -> None:
    result = create_backup(tmp_path / "set.tar.gz", home=home)
    assert result.archive_path.exists()

    manifest = result.manifest
    assert manifest.profile == "local-full"
    assert manifest.db_dump == "registry.db"
    assert manifest.redacted_config == "config.redacted.yaml"
    assert manifest.object_store_manifest is None
    assert manifest.schema_revision == "1"
    assert manifest.nova_version
    paths = {m.path for m in manifest.members}
    assert "registry.db" in paths
    assert "capsules/run-001/capsule.yaml" in paths
    assert "runs/run-002/capsule.yaml" in paths

    verdict = verify_backup(result.archive_path)
    assert verdict.ok is True
    assert verdict.set_id == manifest.set_id
    assert len(verdict.ok_members) == len(manifest.members)
    assert verdict.mismatched == [] and verdict.missing == []


def test_output_path_may_be_a_directory(home: Path, tmp_path: Path, _no_signing: None) -> None:
    out_dir = tmp_path / "backups"
    out_dir.mkdir()
    result = create_backup(out_dir, home=home)
    assert result.archive_path.parent == out_dir
    assert result.manifest.set_id in result.archive_path.name


def test_create_without_registry_fails(tmp_path: Path, _no_signing: None) -> None:
    empty_home = tmp_path / "empty-home"
    empty_home.mkdir()
    with pytest.raises(BackupCreateError, match="registry.db"):
        create_backup(tmp_path / "set.tar.gz", home=empty_home)


# ---------------------------------------------------------------------------
# Tamper detection
# ---------------------------------------------------------------------------

def test_tampered_member_fails_verify(home: Path, tmp_path: Path, _no_signing: None) -> None:
    result = create_backup(tmp_path / "set.tar.gz", home=home)

    def flip(workdir: Path) -> None:
        target = workdir / "capsules" / "run-001" / "capsule.yaml"
        target.write_text("run_id: EVIL\n")

    tampered = _tamper(result.archive_path, flip)
    verdict = verify_backup(tampered)
    assert verdict.ok is False
    assert [c.path for c in verdict.mismatched] == ["capsules/run-001/capsule.yaml"]


def test_missing_member_fails_verify(home: Path, tmp_path: Path, _no_signing: None) -> None:
    result = create_backup(tmp_path / "set.tar.gz", home=home)
    workdir = tmp_path / "unpack"
    with tarfile.open(result.archive_path, "r:gz") as tar:
        members = [m.name for m in tar.getmembers() if m.isfile()]
        tar.extractall(workdir, filter="data")
    members.remove("registry.db")
    stripped = tmp_path / "stripped.tar.gz"
    with tarfile.open(stripped, "w:gz") as tar:
        for name in members:
            tar.add(workdir / name, arcname=name)

    verdict = verify_backup(stripped)
    assert verdict.ok is False
    assert [c.path for c in verdict.missing] == ["registry.db"]


def test_unknown_manifest_key_rejected(home: Path, tmp_path: Path, _no_signing: None) -> None:
    from novafabric.backup.verify import BackupVerifyError

    result = create_backup(tmp_path / "set.tar.gz", home=home)

    def add_key(workdir: Path) -> None:
        manifest = json.loads((workdir / "manifest.json").read_text())
        manifest["smuggled"] = True
        (workdir / "manifest.json").write_text(json.dumps(manifest))

    tampered = _tamper(result.archive_path, add_key)
    with pytest.raises(BackupVerifyError, match="manifest schema"):
        verify_backup(tampered)


# ---------------------------------------------------------------------------
# Normative exclusions (ADR-0181 D3)
# ---------------------------------------------------------------------------

def test_key_material_never_lands_in_the_tarball(
    home: Path, tmp_path: Path, _no_signing: None
) -> None:
    result = create_backup(tmp_path / "set.tar.gz", home=home)
    with tarfile.open(result.archive_path, "r:gz") as tar:
        names = tar.getnames()
    for name in names:
        assert "keys/" not in name and not name.startswith("keys")
        assert not name.endswith((".pem", ".key"))
        assert ".serve-token" not in name and ".server-token" not in name
    # The stray key inside the capsule tree was also filtered.
    assert "capsules/run-001/stray.key" not in names
    assert not any(m.path.endswith((".pem", ".key")) for m in result.manifest.members)


def test_config_is_redacted_in_the_set(home: Path, tmp_path: Path, _no_signing: None) -> None:
    result = create_backup(tmp_path / "set.tar.gz", home=home)
    with tarfile.open(result.archive_path, "r:gz") as tar:
        fh = tar.extractfile("config.redacted.yaml")
        assert fh is not None
        redacted = fh.read().decode()
    assert SECRET not in redacted
    assert "region: eu" in redacted  # non-secret content survives


@pytest.mark.parametrize(
    "path",
    [
        "keys/ed25519.pem",
        "nested/keys/x.txt",
        "signing.key",
        "a/b/cert.pem",
        ".serve-token",
        ".server-token",
        ".env",
    ],
)
def test_deny_filter(path: str) -> None:
    assert is_denied(path) is True


def test_deny_filter_allows_normal_members() -> None:
    assert is_denied("capsules/run-001/capsule.yaml") is False
    assert is_denied("registry.db") is False


# ---------------------------------------------------------------------------
# Live-writer safety (ADR-0181 D5 — SQLite online-backup API)
# ---------------------------------------------------------------------------

def test_create_while_a_live_connection_holds_the_db(
    home: Path, tmp_path: Path, _no_signing: None
) -> None:
    live = sqlite3.connect(home / "registry.db")
    try:
        live.execute("INSERT INTO assets VALUES ('asset-live')")
        live.commit()
        live.execute("BEGIN")
        live.execute("INSERT INTO assets VALUES ('uncommitted')")

        result = create_backup(tmp_path / "set.tar.gz", home=home)
    finally:
        live.rollback()
        live.close()

    # Snapshot is consistent and contains only committed data.
    workdir = tmp_path / "unpack-live"
    with tarfile.open(result.archive_path, "r:gz") as tar:
        tar.extractall(workdir, filter="data")
    conn = sqlite3.connect(workdir / "registry.db")
    rows = {r[0] for r in conn.execute("SELECT name FROM assets")}
    conn.close()
    assert "asset-a" in rows and "asset-live" in rows
    assert "uncommitted" not in rows


# ---------------------------------------------------------------------------
# Signing honesty (worm-conformance A5 pattern) + DSSE
# ---------------------------------------------------------------------------

def test_unsigned_honesty_fields(home: Path, tmp_path: Path, _no_signing: None) -> None:
    result = create_backup(tmp_path / "set.tar.gz", home=home)
    manifest = result.manifest
    assert manifest.signing_status == "unsigned"
    assert manifest.signature is None
    assert manifest.signing_detail is not None and "NOT cryptographically signed" in (
        manifest.signing_detail
    )
    with tarfile.open(result.archive_path, "r:gz") as tar:
        assert "manifest.dsse.json" not in tar.getnames()

    verdict = verify_backup(result.archive_path)
    assert verdict.ok is True
    assert verdict.signing_status == "unsigned"
    assert verdict.signature_verified is None


def test_signed_manifest_when_novaseal_local_configured(
    home: Path, tmp_path: Path, novaseal_local: Path
) -> None:
    result = create_backup(tmp_path / "set.tar.gz", home=home)
    manifest = result.manifest
    assert manifest.signing_status == "signed"
    assert manifest.signature is not None
    assert manifest.signature.algorithm == "ecdsa-p256-sha256"
    assert manifest.signature.key_id and manifest.signature.sig
    with tarfile.open(result.archive_path, "r:gz") as tar:
        assert "manifest.dsse.json" in tar.getnames()

    verdict = verify_backup(result.archive_path)
    assert verdict.ok is True
    assert verdict.signing_status == "signed"
    assert verdict.signature_verified is True


def test_signed_manifest_tamper_breaks_dsse(
    home: Path, tmp_path: Path, novaseal_local: Path
) -> None:
    result = create_backup(tmp_path / "set.tar.gz", home=home)

    def edit_manifest(workdir: Path) -> None:
        manifest = json.loads((workdir / "manifest.json").read_text())
        manifest["created_at"] = "1999-01-01T00:00:00+00:00"
        (workdir / "manifest.json").write_text(json.dumps(manifest))

    tampered = _tamper(result.archive_path, edit_manifest)
    verdict = verify_backup(tampered)
    assert verdict.ok is False
    assert verdict.signature_verified is False
    assert any("signature" in e.lower() for e in verdict.errors)


# ---------------------------------------------------------------------------
# Postgres profile (ADR-0181 second slice) — pg_dump member, DSN hygiene
# ---------------------------------------------------------------------------

FAKE_DSN = "postgresql://nova:sup3r-secret-pw@db.example.internal:5432/novadb"


@pytest.fixture()
def fake_pg_dump(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A fake pg_dump on PATH that writes a deterministic custom-format stub."""
    bindir = tmp_path / "fake-bin"
    bindir.mkdir()
    script = bindir / "pg_dump"
    script.write_text(
        "#!/bin/sh\n"
        'out=""\nprev=""\n'
        'for a in "$@"; do\n'
        '  if [ "$prev" = "--file" ]; then out="$a"; fi\n'
        '  prev="$a"\n'
        "done\n"
        'printf "PGDMP-fake-custom-format" > "$out"\n'
    )
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    return bindir


def test_pg_profile_produces_dump_member_and_manifest(
    home: Path, tmp_path: Path, _no_signing: None, fake_pg_dump: Path
) -> None:
    result = create_backup(
        tmp_path / "pg-set.tar.gz", home=home, profile="pg", dsn=FAKE_DSN
    )
    manifest = result.manifest
    assert manifest.profile == "pg-dump"
    assert manifest.db_dump == "db.pgdump"
    assert manifest.db_target == "db.example.internal/novadb"  # redacted, no creds
    kinds = {m.path: m.kind for m in manifest.members}
    assert kinds["db.pgdump"] == "db_dump"
    assert kinds["registry.db"] == "registry"  # local registry still included

    verdict = verify_backup(result.archive_path)
    assert verdict.ok is True
    assert verdict.profile == "pg-dump"


def test_pg_profile_dsn_never_in_manifest_or_tarball_bytes(
    home: Path, tmp_path: Path, _no_signing: None, fake_pg_dump: Path
) -> None:
    result = create_backup(
        tmp_path / "pg-set.tar.gz", home=home, profile="pg", dsn=FAKE_DSN
    )
    manifest_json = json.dumps(result.manifest.model_dump(mode="json"))
    assert FAKE_DSN not in manifest_json
    assert "sup3r-secret-pw" not in manifest_json
    assert "nova:" not in manifest_json

    # Scan every decompressed byte of the set: the DSN travels nowhere.
    blob = b""
    with tarfile.open(result.archive_path, "r:gz") as tar:
        for member in tar.getmembers():
            fh = tar.extractfile(member)
            if fh is not None:
                blob += fh.read()
    assert FAKE_DSN.encode() not in blob
    assert b"sup3r-secret-pw" not in blob


def test_pg_profile_reads_dsn_from_nova_dsn_env(
    home: Path,
    tmp_path: Path,
    _no_signing: None,
    fake_pg_dump: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NOVA_DSN", FAKE_DSN)
    result = create_backup(tmp_path / "pg-set.tar.gz", home=home, profile="pg")
    assert result.manifest.db_target == "db.example.internal/novadb"


def test_pg_profile_without_dsn_fails_clearly(
    home: Path,
    tmp_path: Path,
    _no_signing: None,
    fake_pg_dump: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("NOVA_DSN", raising=False)
    monkeypatch.delenv("NOVAFABRIC_POSTGRES_DSN", raising=False)
    with pytest.raises(BackupCreateError, match="NOVA_DSN"):
        create_backup(tmp_path / "pg-set.tar.gz", home=home, profile="pg")


def test_pg_dump_binary_absent_named_error_with_install_hint(
    home: Path, tmp_path: Path, _no_signing: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.backup.create import PgDumpNotFoundError

    empty_bin = tmp_path / "empty-bin"
    empty_bin.mkdir()
    monkeypatch.setenv("PATH", str(empty_bin))
    with pytest.raises(PgDumpNotFoundError, match="postgresql-client"):
        create_backup(tmp_path / "pg-set.tar.gz", home=home, profile="pg", dsn=FAKE_DSN)


def test_pg_dump_failure_scrubs_dsn_from_error(
    home: Path, tmp_path: Path, _no_signing: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    bindir = tmp_path / "fail-bin"
    bindir.mkdir()
    script = bindir / "pg_dump"
    script.write_text(
        '#!/bin/sh\necho "pg_dump: error: connection to \\"$5\\" failed" >&2\nexit 1\n'
    )
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    with pytest.raises(BackupCreateError) as excinfo:
        create_backup(tmp_path / "pg-set.tar.gz", home=home, profile="pg", dsn=FAKE_DSN)
    assert FAKE_DSN not in str(excinfo.value)
    assert "sup3r-secret-pw" not in str(excinfo.value)


def test_unknown_profile_rejected(home: Path, tmp_path: Path, _no_signing: None) -> None:
    with pytest.raises(BackupCreateError, match="Unknown backup profile"):
        create_backup(tmp_path / "set.tar.gz", home=home, profile="cloud")


@pytest.mark.skip(
    reason=(
        "Live-Postgres verification of the pg profile is infra-gated: pg_dump and "
        "a reachable Postgres are not available on this machine (ADR-0181 second "
        "slice ships with a fake-pg_dump contract test; run this against a real "
        "DSN when server infra exists)."
    )
)
def test_pg_profile_against_live_postgres() -> None:  # pragma: no cover
    raise NotImplementedError


# ---------------------------------------------------------------------------
# CLI smoke
# ---------------------------------------------------------------------------

def test_cli_backup_help() -> None:
    result = runner.invoke(app, ["backup", "--help"])
    assert result.exit_code == 0
    assert "create" in result.output and "verify" in result.output


def test_cli_create_and_verify_round_trip(
    home: Path, tmp_path: Path, _no_signing: None
) -> None:
    out = tmp_path / "cli-set.tar.gz"
    created = runner.invoke(app, ["backup", "create", "-o", str(out), "--home", str(home)])
    assert created.exit_code == 0, created.output
    assert "Backup set written" in created.output
    assert "unsigned" in created.output  # honest CLI output

    verified = runner.invoke(app, ["backup", "verify", str(out)])
    assert verified.exit_code == 0, verified.output
    assert "verified" in verified.output


def test_cli_verify_exits_1_on_mismatch(
    home: Path, tmp_path: Path, _no_signing: None
) -> None:
    result = create_backup(tmp_path / "set.tar.gz", home=home)

    def flip(workdir: Path) -> None:
        (workdir / "registry.db").write_bytes(b"not a database")

    tampered = _tamper(result.archive_path, flip)
    verified = runner.invoke(app, ["backup", "verify", str(tampered)])
    assert verified.exit_code == 1
    assert "FAILED" in verified.output


def test_cli_verify_missing_set_exits_1(tmp_path: Path) -> None:
    verified = runner.invoke(app, ["backup", "verify", str(tmp_path / "nope.tar.gz")])
    assert verified.exit_code == 1


# ---------------------------------------------------------------------------
# The DSSE check is against the key the set carries: name that key
# ---------------------------------------------------------------------------
#
# `nova backup verify` printed "DSSE signature verified", but the envelope carries
# its own certificate and nothing compares it with the deployment's key: anyone
# who rewrites a set can re-sign it with a key of their own and the check passes.
# The verdict now names the signer key (sha256 over its DER SubjectPublicKeyInfo,
# what `openssl x509 -pubkey | openssl pkey -pubin -outform DER | sha256sum` gives),
# and the CLI says what was and was not checked.


def _spki_fingerprint_of_cert(cert_path: Path) -> str:
    import hashlib

    cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
    der = cert.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return "sha256:" + hashlib.sha256(der).hexdigest()


def _cert_path(novaseal_yaml: Path) -> Path:
    import yaml

    return Path(yaml.safe_load(novaseal_yaml.read_text())["cert_path"])


def test_a_signed_verdict_names_the_signer_key(
    home: Path, tmp_path: Path, novaseal_local: Path
) -> None:
    result = create_backup(tmp_path / "set.tar.gz", home=home)
    verdict = verify_backup(result.archive_path)
    assert verdict.signature_verified is True
    assert verdict.signer_fingerprints == [_spki_fingerprint_of_cert(_cert_path(novaseal_local))]


def test_an_unsigned_verdict_names_no_signer(
    home: Path, tmp_path: Path, _no_signing: None
) -> None:
    verdict = verify_backup(create_backup(tmp_path / "set.tar.gz", home=home).archive_path)
    assert verdict.signer_fingerprints == []


def test_a_set_signed_by_any_other_key_also_passes_so_the_signer_is_shown(
    home: Path, tmp_path: Path, novaseal_local: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The limit this change makes visible: a valid signature under a different key."""
    ours = verify_backup(create_backup(tmp_path / "ours.tar.gz", home=home).archive_path)

    other_key = ec.generate_private_key(ec.SECP256R1())
    material = tmp_path / "other"
    material.mkdir()
    (material / "k.pem").write_bytes(other_key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ))
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Someone-Else")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name)
        .public_key(other_key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now).not_valid_after(now + datetime.timedelta(days=1))
        .sign(other_key, hashes.SHA256())
    )
    (material / "c.crt").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    cfg = material / "novaseal.yaml"
    cfg.write_text(
        f"profile: local\nkey_path: {material / 'k.pem'}\ncert_path: {material / 'c.crt'}\n"
        f"merkle_db: {material / 'merkle.db'}\n"
    )
    monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", str(cfg))
    theirs = verify_backup(create_backup(tmp_path / "theirs.tar.gz", home=home).archive_path)

    assert ours.signature_verified is True and theirs.signature_verified is True
    assert theirs.signer_fingerprints == [_spki_fingerprint_of_cert(material / "c.crt")]
    assert theirs.signer_fingerprints != ours.signer_fingerprints


def test_cli_verify_says_whose_key_was_checked_not_just_verified(
    home: Path, tmp_path: Path, novaseal_local: Path
) -> None:
    out = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    res = runner.invoke(app, ["backup", "verify", str(out)])
    assert res.exit_code == 0, res.output
    text = " ".join(res.output.split())
    assert "DSSE signature verified" not in text
    assert "the key the set carries" in text
    assert _spki_fingerprint_of_cert(_cert_path(novaseal_local)) in text
    assert "does not show who signed it" in text


# ---------------------------------------------------------------------------
# ADR-0331: --signer-key pins the trust anchor
# ---------------------------------------------------------------------------
#
# A valid signature under the key the set carries shows integrity, not origin.
# With a pinned signer key (a PEM public key or certificate, or the sha256: SPKI
# fingerprint verify prints) a set passes only if a signature that verifies on
# its own was made with that key.


def _other_signer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Switch signing to a fresh key and return that key's certificate path."""
    other_key = ec.generate_private_key(ec.SECP256R1())
    material = tmp_path / "other-signer"
    material.mkdir()
    (material / "k.pem").write_bytes(other_key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ))
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Someone-Else")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name)
        .public_key(other_key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now).not_valid_after(now + datetime.timedelta(days=1))
        .sign(other_key, hashes.SHA256())
    )
    (material / "c.crt").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    cfg = material / "novaseal.yaml"
    cfg.write_text(
        f"profile: local\nkey_path: {material / 'k.pem'}\ncert_path: {material / 'c.crt'}\n"
        f"merkle_db: {material / 'merkle.db'}\n"
    )
    monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", str(cfg))
    return material / "c.crt"


def _public_key_pem(cert_path: Path, dest: Path) -> Path:
    cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
    dest.write_bytes(cert.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    ))
    return dest


@pytest.fixture()
def _no_alert(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "novafabric.events.sources.emit_backup_failed_alert", lambda *a, **k: None
    )


def test_resolve_signer_key_from_certificate_and_public_key_agree(
    novaseal_local: Path, tmp_path: Path
) -> None:
    from novafabric.backup.verify import resolve_signer_key

    cert = _cert_path(novaseal_local)
    expected = _spki_fingerprint_of_cert(cert)
    assert resolve_signer_key(str(cert)) == expected
    assert resolve_signer_key(str(_public_key_pem(cert, tmp_path / "pub.pem"))) == expected
    # A fingerprint is taken as given, normalised to lower-case hex.
    assert resolve_signer_key(expected.upper().replace("SHA256:", "sha256:")) == expected


@pytest.mark.parametrize(
    "value",
    ["sha256:", "sha256:xyz", "sha256:" + "0" * 63, "sha256:" + "g" * 64],
)
def test_resolve_signer_key_rejects_malformed_fingerprints(value: str) -> None:
    from novafabric.backup.verify import SignerKeyError, resolve_signer_key

    with pytest.raises(SignerKeyError, match="sha256:<64 hex digits>"):
        resolve_signer_key(value)


def test_resolve_signer_key_rejects_unusable_files(tmp_path: Path) -> None:
    from novafabric.backup.verify import SignerKeyError, resolve_signer_key

    with pytest.raises(SignerKeyError, match="Cannot read"):
        resolve_signer_key(str(tmp_path / "absent.pem"))
    with pytest.raises(SignerKeyError, match="Cannot read"):
        resolve_signer_key(str(tmp_path))  # a directory

    garbage = tmp_path / "garbage.pem"
    garbage.write_text("not a key\n")
    with pytest.raises(SignerKeyError, match="not a PEM public key"):
        resolve_signer_key(str(garbage))

    # A private key passed by mistake is refused and its bytes are not echoed.
    private = tmp_path / "private.pem"
    private.write_bytes(ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ))
    with pytest.raises(SignerKeyError) as excinfo:
        resolve_signer_key(str(private))
    assert "PRIVATE KEY" not in str(excinfo.value)

    huge = tmp_path / "huge.pem"
    huge.write_bytes(b"A" * ((1 << 20) + 1))
    with pytest.raises(SignerKeyError, match="larger than"):
        resolve_signer_key(str(huge))


def test_pinned_signer_key_match_passes(
    home: Path, tmp_path: Path, novaseal_local: Path
) -> None:
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    pin = _spki_fingerprint_of_cert(_cert_path(novaseal_local))
    verdict = verify_backup(archive, signer_key=pin)
    assert verdict.ok is True
    assert verdict.signer_pinned is True
    assert verdict.pinned_signer_fingerprint == pin
    assert verdict.errors == []


def test_pinned_signer_key_mismatch_fails_and_names_both_keys(
    home: Path, tmp_path: Path, novaseal_local: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ours = _spki_fingerprint_of_cert(_cert_path(novaseal_local))
    theirs_cert = _other_signer(tmp_path, monkeypatch)
    archive = create_backup(tmp_path / "theirs.tar.gz", home=home).archive_path

    verdict = verify_backup(archive, signer_key=ours)
    assert verdict.signature_verified is True  # intact under its own key ...
    assert verdict.signer_pinned is False  # ... but not ours
    assert verdict.ok is False
    message = " ".join(verdict.errors)
    assert ours in message and _spki_fingerprint_of_cert(theirs_cert) in message


def test_pinned_signer_key_fails_an_unsigned_set(
    home: Path, tmp_path: Path, _no_signing: None
) -> None:
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    verdict = verify_backup(archive, signer_key="sha256:" + "a" * 64)
    assert verdict.signature_verified is None
    assert verdict.signer_pinned is False
    assert verdict.ok is False
    assert any("unsigned" in e for e in verdict.errors)


def test_pinned_signer_key_fails_a_broken_signature(
    home: Path, tmp_path: Path, novaseal_local: Path
) -> None:
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path

    def edit_manifest(workdir: Path) -> None:
        manifest = json.loads((workdir / "manifest.json").read_text())
        manifest["created_at"] = "1999-01-01T00:00:00+00:00"
        (workdir / "manifest.json").write_text(json.dumps(manifest))

    verdict = verify_backup(
        _tamper(archive, edit_manifest),
        signer_key=_spki_fingerprint_of_cert(_cert_path(novaseal_local)),
    )
    assert verdict.signature_verified is False
    assert verdict.signer_pinned is False
    assert verdict.ok is False


def test_an_entry_that_only_names_the_pinned_key_does_not_satisfy_the_pin(
    home: Path, tmp_path: Path, novaseal_local: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """verify_envelope accepts ANY valid signature: an attacker re-signs with their
    own key and adds an entry carrying our certificate with a signature that does
    not verify under it. Only an entry that verifies on its own names a signer."""
    import base64

    our_cert = _cert_path(novaseal_local)
    ours = _spki_fingerprint_of_cert(our_cert)
    _other_signer(tmp_path, monkeypatch)
    archive = create_backup(tmp_path / "theirs.tar.gz", home=home).archive_path
    our_der = x509.load_pem_x509_certificate(our_cert.read_bytes()).public_bytes(
        serialization.Encoding.DER
    )

    def add_forged_entry(workdir: Path) -> None:
        env = json.loads((workdir / "manifest.dsse.json").read_text())
        forged = dict(env["signatures"][0])
        forged["cert"] = base64.b64encode(our_der).decode("ascii")
        forged.pop("pubkey", None)
        env["signatures"].append(forged)
        (workdir / "manifest.dsse.json").write_text(json.dumps(env))

    verdict = verify_backup(_tamper(archive, add_forged_entry), signer_key=ours)
    assert verdict.signature_verified is True  # the attacker's own entry verifies
    assert ours not in verdict.signer_fingerprints
    assert verdict.signer_pinned is False
    assert verdict.ok is False


def test_without_signer_key_verify_is_unchanged(
    home: Path, tmp_path: Path, novaseal_local: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _other_signer(tmp_path, monkeypatch)
    archive = create_backup(tmp_path / "theirs.tar.gz", home=home).archive_path
    verdict = verify_backup(archive)
    assert verdict.ok is True  # another signer is not a failure without a pin
    assert verdict.signer_pinned is None
    assert verdict.pinned_signer_fingerprint is None

    res = runner.invoke(app, ["backup", "verify", str(archive)])
    assert res.exit_code == 0, res.output
    assert "does not show who signed it" in " ".join(res.output.split())


def test_cli_verify_signer_key_certificate_match_exits_0(
    home: Path, tmp_path: Path, novaseal_local: Path
) -> None:
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    cert = _cert_path(novaseal_local)
    res = runner.invoke(app, ["backup", "verify", str(archive), "--signer-key", str(cert)])
    assert res.exit_code == 0, res.output
    text = " ".join(res.output.split())
    assert "made with the pinned signer key" in text
    assert _spki_fingerprint_of_cert(cert) in text
    assert "does not show who signed it" not in text


def test_cli_verify_signer_key_fingerprint_and_public_key_match_exit_0(
    home: Path, tmp_path: Path, novaseal_local: Path
) -> None:
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    cert = _cert_path(novaseal_local)
    for value in (
        _spki_fingerprint_of_cert(cert),
        str(_public_key_pem(cert, tmp_path / "pub.pem")),
    ):
        res = runner.invoke(app, ["backup", "verify", str(archive), "--signer-key", value])
        assert res.exit_code == 0, res.output


def test_cli_verify_signer_key_mismatch_exits_1_naming_both(
    home: Path,
    tmp_path: Path,
    novaseal_local: Path,
    monkeypatch: pytest.MonkeyPatch,
    _no_alert: None,
) -> None:
    our_cert = _cert_path(novaseal_local)
    theirs_cert = _other_signer(tmp_path, monkeypatch)
    archive = create_backup(tmp_path / "theirs.tar.gz", home=home).archive_path
    res = runner.invoke(
        app, ["backup", "verify", str(archive), "--signer-key", str(our_cert)]
    )
    assert res.exit_code == 1, res.output
    text = " ".join(res.output.split())
    assert "Signer key mismatch" in text
    assert _spki_fingerprint_of_cert(our_cert) in text
    assert _spki_fingerprint_of_cert(theirs_cert) in text
    assert "FAILED" in text


def test_cli_verify_bad_signer_key_file_exits_2_without_checking(
    home: Path, tmp_path: Path, novaseal_local: Path
) -> None:
    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path
    bad = tmp_path / "bad.pem"
    bad.write_text("nope\n")
    for value in (str(bad), str(tmp_path / "absent.pem"), "sha256:abc"):
        res = runner.invoke(app, ["backup", "verify", str(archive), "--signer-key", value])
        assert res.exit_code == 2, res.output
        assert "--signer-key" in strip_ansi(res.output)
        assert "Members:" not in res.output  # the set was not checked


def test_cli_verify_help_lists_signer_key() -> None:
    res = runner.invoke(app, ["backup", "verify", "--help"])
    assert res.exit_code == 0
    assert_flag_in_help(res, "--signer-key")


def test_restore_refuses_a_set_signed_by_another_key_before_writing(
    home: Path, tmp_path: Path, novaseal_local: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.backup.restore import RestoreError, restore_backup

    ours = _spki_fingerprint_of_cert(_cert_path(novaseal_local))
    _other_signer(tmp_path, monkeypatch)
    archive = create_backup(tmp_path / "theirs.tar.gz", home=home).archive_path
    target = tmp_path / "restore-target"

    with pytest.raises(RestoreError, match="Signer key mismatch"):
        restore_backup(archive, home=target, signer_key=ours)
    assert not target.exists()


def test_cli_restore_signer_key_mismatch_exits_1(
    home: Path,
    tmp_path: Path,
    novaseal_local: Path,
    monkeypatch: pytest.MonkeyPatch,
    _no_alert: None,
) -> None:
    our_cert = _cert_path(novaseal_local)
    _other_signer(tmp_path, monkeypatch)
    archive = create_backup(tmp_path / "theirs.tar.gz", home=home).archive_path
    target = tmp_path / "cli-restore-target"

    res = runner.invoke(
        app,
        ["restore", str(archive), "--home", str(target), "--signer-key", str(our_cert)],
    )
    assert res.exit_code == 1, res.output
    assert "Signer key mismatch" in " ".join(res.output.split())
    assert not target.exists()


def test_cli_restore_bad_signer_key_exits_2_before_reading_the_set(tmp_path: Path) -> None:
    target = tmp_path / "cli-restore-target"
    res = runner.invoke(
        app,
        [
            "restore", str(tmp_path / "absent.tar.gz"), "--home", str(target),
            "--signer-key", str(tmp_path / "absent.pem"),
        ],
    )
    assert res.exit_code == 2, res.output
    assert "--signer-key" in res.output
    assert not target.exists()


def test_an_entry_whose_signature_does_not_verify_names_no_signer(
    home: Path, tmp_path: Path, novaseal_local: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The envelope passes when ANY signature verifies, so an extra entry carrying
    another certificate with a signature that does not verify under it must not
    be listed as a signer."""
    import base64

    our_cert = _cert_path(novaseal_local)
    ours = _spki_fingerprint_of_cert(our_cert)

    other_key = ec.generate_private_key(ec.SECP256R1())
    material = tmp_path / "other"
    material.mkdir()
    (material / "k.pem").write_bytes(other_key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ))
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Someone-Else")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name)
        .public_key(other_key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now).not_valid_after(now + datetime.timedelta(days=1))
        .sign(other_key, hashes.SHA256())
    )
    (material / "c.crt").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    cfg = material / "novaseal.yaml"
    cfg.write_text(
        f"profile: local\nkey_path: {material / 'k.pem'}\ncert_path: {material / 'c.crt'}\n"
        f"merkle_db: {material / 'merkle.db'}\n"
    )
    monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", str(cfg))
    archive = create_backup(tmp_path / "theirs.tar.gz", home=home).archive_path
    our_der = x509.load_pem_x509_certificate(our_cert.read_bytes()).public_bytes(
        serialization.Encoding.DER
    )

    def add_forged_entry(workdir: Path) -> None:
        env = json.loads((workdir / "manifest.dsse.json").read_text())
        forged = dict(env["signatures"][0])
        forged["cert"] = base64.b64encode(our_der).decode("ascii")
        forged.pop("pubkey", None)
        env["signatures"].append(forged)
        (workdir / "manifest.dsse.json").write_text(json.dumps(env))

    tampered = _tamper(archive, add_forged_entry)
    verdict = verify_backup(tampered)
    assert verdict.signature_verified is True  # the genuine entry still verifies
    assert verdict.signer_fingerprints == [_spki_fingerprint_of_cert(material / "c.crt")]
    assert ours not in verdict.signer_fingerprints

    res = runner.invoke(app, ["backup", "verify", str(tampered)])
    assert ours not in " ".join(res.output.split())
