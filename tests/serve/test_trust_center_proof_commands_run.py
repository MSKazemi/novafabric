"""The ``nova verify`` commands the Trust Center shows really run (issue #271).

The dashboard (``ui/dashboard/src/components/dashboard/trust/checks.ts``) tells an
auditor which ``nova verify`` command re-checks each per-check row. Nothing proved
those strings are runnable as written. This test reads the command templates out of
the TypeScript source, fills in the capsule path the way ``verifyCommands`` does,
and runs them through the real CLI (``CliRunner``, never a subprocess): exit 0 for an
intact sealed capsule, a clear nonzero ``SystemExit`` once a byte of a sealed member
is flipped. It also pins that every per-check row names a non-empty proof command.
"""

from __future__ import annotations

import datetime
import json
import os
import re
import shlex
from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from typer.testing import CliRunner

from novafabric.capture.finalize import evidence_digests
from novafabric.cli.main import app as cli_app
from novafabric.trust.novaseal import KeyConfig, NovaSeal

RUN_ID = "01HTRUSTPROOFCOMMAND00000"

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


def _ts() -> str:
    return _CHECKS_TS.read_text(encoding="utf-8")


def _command_templates() -> dict[str, str]:
    """``verifyCommands`` entries as ``{key: "nova verify ... ${dir}"}``."""
    block = _ts().split("export function verifyCommands", 1)[1].split("\n}\n", 1)[0]
    found = dict(re.findall(r"^\s+(\w+): `(nova verify[^`]*)`,?$", block, flags=re.M))
    assert {"json", "caBundle", "tsaBundle", "sealConfig", "strict"} <= set(found), found
    return found


def _cli_proof() -> dict[str, str]:
    """``CLI_PROOF``: check id -> the ``verifyCommands`` key that re-checks it."""
    block = _ts().split("export const CLI_PROOF", 1)[1].split("};", 1)[0]
    return dict(re.findall(r"'([a-z-]+)':\s*'(\w+)'", block))


def _json_fields() -> dict[str, list[str]]:
    block = _ts().split("export const VERIFY_JSON_FIELDS", 1)[1].split("};", 1)[0]
    return {
        check: re.findall(r"'([a-z_]+)'", values)
        for check, values in re.findall(r"'([a-z-]+)':\s*\[([^\]]*)\]", block)
    }


def _argv(template: str, capsule: Path, fill: dict[str, Path]) -> list[str]:
    """The displayed command as argv for the in-process CLI (``nova`` dropped)."""
    text = template.replace("${dir}", shlex.quote(str(capsule)))
    for placeholder, path in fill.items():
        text = text.replace(placeholder, shlex.quote(str(path)))
    argv = shlex.split(text)
    assert argv[0] == "nova", argv
    assert "<" not in text, f"unfilled placeholder in {text!r}"
    return argv[1:]


def _identity(tmp_path: Path) -> tuple[Path, Path]:
    key = ec.generate_private_key(ec.SECP256R1())
    key_path = tmp_path / "seal.key"
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "trust-proof-command")])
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
    cert_path = tmp_path / "seal.crt"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return key_path, cert_path


def _sealed_capsule(tmp_path: Path) -> tuple[Path, Path]:
    """A small really-sealed capsule and the signer certificate (reused as a CA bundle)."""
    capsule = tmp_path / "runs" / RUN_ID
    (capsule / "outputs").mkdir(parents=True)
    (capsule / "outputs" / "stdout.txt").write_text("hello\n")
    manifest: dict[str, object] = {"run_id": RUN_ID, "status": "success"}
    manifest["evidence_digests"] = evidence_digests(capsule)
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    key_path, cert_path = _identity(tmp_path)
    seal = NovaSeal(
        config=KeyConfig(profile="local", key_path=str(key_path), cert_path=str(cert_path)),
        tsa_url="",
        db_path=str(tmp_path / "sealer" / "merkle.db"),
    )
    bundle = seal.seal(manifest)
    seal.__dict__["_merkle"].close()
    seal_dir = capsule / ".seal"
    seal_dir.mkdir()
    (seal_dir / "manifest.dsse").write_bytes(bundle.dsse_envelope)
    (seal_dir / "log-entry.json").write_text(json.dumps(bundle.log_entry))
    return capsule, cert_path


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.delenv("NOVAFABRIC_SEAL_CONFIG", raising=False)
    monkeypatch.delenv("NOVAFABRIC_SEAL_DB_PATH", raising=False)
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    yield
    # `nova verify --seal-config` writes this variable straight into os.environ,
    # which monkeypatch does not track: clear it so no later test inherits it.
    os.environ.pop("NOVAFABRIC_SEAL_CONFIG", None)


def test_the_displayed_verify_command_passes_on_an_intact_capsule(tmp_path: Path) -> None:
    capsule, _ = _sealed_capsule(tmp_path)
    argv = _argv(_command_templates()["json"], capsule, {})
    result = CliRunner().invoke(cli_app, argv)
    assert isinstance(result.exception, (SystemExit, type(None))), result.output
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["valid"] is True


def test_the_displayed_verify_command_fails_clearly_on_a_flipped_byte(tmp_path: Path) -> None:
    capsule, _ = _sealed_capsule(tmp_path)
    member = capsule / "outputs" / "stdout.txt"
    data = bytearray(member.read_bytes())
    data[0] ^= 0x01
    member.write_bytes(bytes(data))
    argv = _argv(_command_templates()["json"], capsule, {})
    result = CliRunner().invoke(cli_app, argv)
    assert isinstance(result.exception, SystemExit), result.output
    assert result.exit_code == 1, result.output
    payload = json.loads(result.stdout)
    assert payload["valid"] is False
    assert any("outputs/stdout.txt" in str(e) for e in payload["binding_errors"]), payload


def test_every_displayed_command_is_accepted_by_the_cli(tmp_path: Path) -> None:
    """No displayed command is a usage error (exit 2): every flag exists and combines.

    Placeholders are filled with a real file; the verdict (0 or 1) may differ by
    command because the certificate is a throwaway self-signed one, but exit 2 or a
    crash means the dashboard is showing an auditor a command that cannot run.
    """
    capsule, cert = _sealed_capsule(tmp_path)
    novaseal_yaml = tmp_path / "novaseal.yaml"
    novaseal_yaml.write_text(
        yaml.safe_dump(
            {
                "profile": "local",
                "key_path": str(tmp_path / "seal.key"),
                "cert_path": str(cert),
                "merkle_db": str(tmp_path / "sealer" / "merkle.db"),
            }
        )
    )
    fill = {
        "<ca-bundle.pem>": cert,
        "<tsa-ca.pem>": cert,
        "<sealer-novaseal.yaml>": novaseal_yaml,
    }
    for key, template in _command_templates().items():
        result = CliRunner().invoke(cli_app, _argv(template, capsule, fill))
        assert isinstance(result.exception, (SystemExit, type(None))), (key, result.output)
        assert result.exit_code in (0, 1), (key, result.exit_code, result.output)


def test_every_per_check_row_has_a_non_empty_cli_proof_command() -> None:
    fields = _json_fields()
    proofs = _cli_proof()
    templates = _command_templates()
    # Guards the parsers: an empty parse must not pass vacuously.
    assert {"signature", "signer-identity", "special-entries"} <= set(fields), fields
    assert set(fields) == set(proofs), (sorted(fields), sorted(proofs))
    for check_id, key in proofs.items():
        assert fields[check_id], f"{check_id} names no nova verify --json key"
        assert key in templates, f"{check_id} points at unknown command {key!r}"
        command = templates[key].replace("${dir}", "<capsule-dir>").strip()
        assert command.startswith("nova verify "), (check_id, command)
        assert len(command.split()) > 3, (check_id, command)
