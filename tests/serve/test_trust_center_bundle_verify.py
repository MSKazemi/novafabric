"""The offline proof runs on an actually exported Evidence Bundle, in a clean environment (#271).

Issue #271 asks that the Trust Center's independent, offline verification instructions
execute on an *exported Evidence Bundle* in a clean environment.
``test_trust_center_proof_commands_run.py`` runs the displayed ``nova verify`` commands
on the sealed capsule directory itself. This module goes one step further:

1. a producer seals a capsule (NovaSeal DSSE over ``evidence_digests``, as the sibling
   test does) and exports it with the real ``nova export-evidence``;
2. the producer's capsule, sealing key, certificate and Merkle log are deleted, and the
   auditor gets a fresh ``HOME``, fresh ``XDG_*`` directories and no ``NOVAFABRIC_*`` /
   ``NOVA_*`` variables, so nothing on the "host" can help the verdict;
3. the auditor verifies the bundle ZIP with ``nova verify <bundle>.zip`` (the bundle
   form ``nova verify --help`` documents), and runs the command the Trust Center displays
   (``nova verify --json <capsule_dir>``) on the ``run-capsule/`` extracted from the bundle;
4. one byte of a sealed member is flipped inside the exported ZIP, and both routes must
   fail with a clean exit 1 naming the file.

What this does NOT show: the Trust Center displays no bundle-specific command; its
``--json`` command is for capsule directories, and on the ZIP itself it is a usage error
(exit 2). The last test pins that, so a change on either side is noticed.

Every CLI call goes through ``CliRunner`` (in-process, never a subprocess); a failure
must be the verifier's own ``SystemExit``, never a traceback.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import shlex
import shutil
import zipfile
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from typer.testing import CliRunner, Result

from novafabric.capture.finalize import evidence_digests
from novafabric.cli.main import app as cli_app
from novafabric.evidence.bundle import REQUIRED_CAPSULE_FILES
from novafabric.evidence.signing import generate_keypair
from novafabric.trust.novaseal import KeyConfig, NovaSeal

RUN_ID = "01HTRUSTBUNDLEVERIFY00000"
SEALED_MEMBER = "outputs/stdout.txt"
BUNDLE_MEMBER = f"run-capsule/{SEALED_MEMBER}"
_ENV_DIRS = ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME")

_CHECKS_TS = (
    Path(__file__).resolve().parents[2]
    / "ui"
    / "dashboard"
    / "src"
    / "components"
    / "dashboard"
    / "trust"
    / "checks.ts"
)

runner = CliRunner()


# ── a clean environment ────────────────────────────────────────────────────────


def _clean_env(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fresh HOME/XDG dirs under *root*, no NovaFabric variables, a private audit log."""
    for name in list(os.environ):
        if name.startswith(("NOVAFABRIC_", "NOVA_")):
            monkeypatch.delenv(name)
    for var in _ENV_DIRS:
        path = root / "env" / var.lower()
        path.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv(var, str(path))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(root / "audit.jsonl"))


# ── producer: a sealed capsule, exported with the real CLI ─────────────────────


def _identity(root: Path) -> tuple[Path, Path]:
    key = ec.generate_private_key(ec.SECP256R1())
    key_path = root / "seal.key"
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "trust-bundle-verify")])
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
    cert_path = root / "seal.crt"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return key_path, cert_path


def _sealed_capsule(root: Path) -> Path:
    """A really-sealed capsule holding every file ``nova export-evidence`` requires."""
    capsule = root / "runs" / RUN_ID
    (capsule / "outputs").mkdir(parents=True)
    (capsule / "inputs").mkdir()
    (capsule / SEALED_MEMBER).write_text("hello\n")
    (capsule / "redaction-proof.json").write_text(
        json.dumps(
            {
                "proof_id": "trust-bundle-verify",
                "chain_hash": "sha256:" + hashlib.sha256(b"trust-bundle-verify").hexdigest(),
                "findings_count": {"total": 0},
                "scanner": {"name": "test"},
                "unsafe_skips": [],
            }
        )
    )
    for name in REQUIRED_CAPSULE_FILES:
        if name != "capsule.yaml" and not (capsule / name).exists():
            (capsule / name).write_text("")
    digests = evidence_digests(capsule)
    assert SEALED_MEMBER in digests and "redaction-proof.json" in digests, sorted(digests)
    manifest: dict[str, object] = {"run_id": RUN_ID, "status": "success"}
    manifest["evidence_digests"] = digests
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest))

    sealer = root / "sealer"
    sealer.mkdir()
    key_path, cert_path = _identity(sealer)
    seal = NovaSeal(
        config=KeyConfig(profile="local", key_path=str(key_path), cert_path=str(cert_path)),
        tsa_url="",
        db_path=str(sealer / "merkle.db"),
    )
    bundle = seal.seal(manifest)
    seal.__dict__["_merkle"].close()
    seal_dir = capsule / ".seal"
    seal_dir.mkdir()
    (seal_dir / "manifest.dsse").write_bytes(bundle.dsse_envelope)
    (seal_dir / "log-entry.json").write_text(json.dumps(bundle.log_entry))
    return capsule


@dataclass(frozen=True)
class HandedOver:
    """What the auditor holds: the bundle ZIP and the exporter's public key, nothing else."""

    bundle: Path
    public_key: Path
    root: Path


def _export_and_hand_over(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HandedOver:
    producer = tmp_path / "producer"
    producer.mkdir()
    _clean_env(producer, monkeypatch)
    capsule = _sealed_capsule(producer)
    priv, pub = generate_keypair(producer / "keys")
    out = producer / "evidence.zip"
    result = runner.invoke(
        cli_app, ["export-evidence", str(capsule), "--key", str(priv), "--output", str(out)]
    )
    assert result.exit_code == 0, result.output
    assert isinstance(result.exception, (SystemExit, type(None))), repr(result.exception)
    with zipfile.ZipFile(out) as zf:
        names = set(zf.namelist())
    # The export really carries the sealed capsule, seal included.
    assert {BUNDLE_MEMBER, "run-capsule/.seal/manifest.dsse", "manifest.json"} <= names

    auditor = tmp_path / "auditor"
    auditor.mkdir()
    handed = HandedOver(auditor / "evidence.zip", auditor / "exporter.pub.pem", auditor)
    shutil.copyfile(out, handed.bundle)
    shutil.copyfile(pub, handed.public_key)
    # Nothing of the producer survives: capsule, seal key, certificate, Merkle log,
    # signing key, producer HOME. The verdict can rest only on what was handed over.
    shutil.rmtree(producer)
    _clean_env(auditor, monkeypatch)
    return handed


def _extract_capsule(bundle: Path, dest: Path) -> Path:
    with zipfile.ZipFile(bundle) as zf:
        zf.extractall(dest)
    capsule = dest / "run-capsule"
    assert (capsule / ".seal" / "manifest.dsse").is_file()
    return capsule


def _flip_byte(src: Path, dest: Path, member: str) -> None:
    """Copy the ZIP *src* to *dest* with the first byte of *member* flipped."""
    flipped = False
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dest, "w") as zout:
        for info in zin.infolist():
            data = zin.read(info)
            if info.filename == member:
                buf = bytearray(data)
                buf[0] ^= 0x01
                data = bytes(buf)
                flipped = True
            zout.writestr(info, data)
    assert flipped, f"{member} is not in {src}"


# ── what the Trust Center displays ─────────────────────────────────────────────


def _displayed_json_command(capsule: Path) -> list[str]:
    """The Trust Center's ``verifyCommands().json`` for *capsule*, as CLI argv."""
    ts = _CHECKS_TS.read_text(encoding="utf-8")
    block = ts.split("export function verifyCommands", 1)[1].split("\n}\n", 1)[0]
    found = dict(re.findall(r"^\s+(\w+): `(nova verify[^`]*)`,?$", block, flags=re.M))
    assert "json" in found, found
    argv = shlex.split(found["json"].replace("${dir}", shlex.quote(str(capsule))))
    assert argv[0] == "nova", argv
    return argv[1:]


def _verify_zip(bundle: Path, *extra: str) -> Result:
    return runner.invoke(cli_app, ["verify", str(bundle), *extra])


def _assert_clean_failure(result: Result) -> None:
    """Exit 1 by the verifier's own decision: CliRunner also exits 1 on a traceback."""
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert result.exit_code == 1, result.output


# ── tests ──────────────────────────────────────────────────────────────────────


def test_the_exported_bundle_verifies_offline_on_a_clean_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    handed = _export_and_hand_over(tmp_path, monkeypatch)
    assert not (tmp_path / "producer").exists()

    result = _verify_zip(handed.bundle)
    assert isinstance(result.exception, (SystemExit, type(None))), repr(result.exception)
    assert result.exit_code == 0, result.output
    assert "Evidence Bundle verification PASSED" in result.output
    assert "signed content only" not in result.output
    assert "signer not pinned" in result.output

    pinned = _verify_zip(handed.bundle, "--public-key", str(handed.public_key))
    assert isinstance(pinned.exception, (SystemExit, type(None))), repr(pinned.exception)
    assert pinned.exit_code == 0, pinned.output
    assert "Signer is the --public-key: OK" in pinned.output


def test_the_displayed_command_passes_on_the_capsule_inside_the_exported_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    handed = _export_and_hand_over(tmp_path, monkeypatch)
    capsule = _extract_capsule(handed.bundle, handed.root / "extracted")

    result = runner.invoke(cli_app, _displayed_json_command(capsule))
    assert isinstance(result.exception, (SystemExit, type(None))), repr(result.exception)
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["valid"] is True, payload
    assert not payload.get("binding_errors"), payload


def test_a_flipped_byte_in_the_exported_bundle_fails_both_routes_clearly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    handed = _export_and_hand_over(tmp_path, monkeypatch)
    tampered = handed.root / "tampered.zip"
    _flip_byte(handed.bundle, tampered, BUNDLE_MEMBER)

    as_zip = _verify_zip(tampered)
    _assert_clean_failure(as_zip)
    assert "Evidence Bundle verification FAILED" in as_zip.output
    assert f"modified: {BUNDLE_MEMBER}" in as_zip.output

    pinned = _verify_zip(tampered, "--public-key", str(handed.public_key))
    _assert_clean_failure(pinned)

    capsule = _extract_capsule(tampered, handed.root / "extracted-tampered")
    displayed = runner.invoke(cli_app, _displayed_json_command(capsule))
    _assert_clean_failure(displayed)
    payload = json.loads(displayed.stdout)
    assert payload["valid"] is False, payload
    assert any(SEALED_MEMBER in str(e) for e in payload["binding_errors"]), payload


def test_the_displayed_json_command_is_for_directories_not_the_bundle_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The CLI's limit, pinned: ``--json`` is for capsule directories, not the ZIP.

    The Trust Center's ``nova verify --json <capsule_dir>`` is a usage error on the ZIP
    itself, which is why it also shows ``nova verify <bundle>.zip`` for a bundle (checked
    for every displayed command in test_trust_center_commands_match_artifact_type.py).
    If the CLI starts accepting ``--json`` on a ZIP, this fails and the Trust Center text
    and docs need a look.
    """
    handed = _export_and_hand_over(tmp_path, monkeypatch)
    result = runner.invoke(cli_app, _displayed_json_command(handed.bundle))
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert result.exit_code == 2, result.output
    # Rich may wrap the message at the runner's terminal width; compare word by word.
    assert "--json is supported for capsule directories" in " ".join(result.output.split())
