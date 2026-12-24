"""Signed text cannot add a line that reads like one ``nova seal`` printed itself.

The approver decides on what ``nova seal approve`` shows. A line break in a signed field,
or spaces that wrap at the edge of the terminal, could show a second ``target_env:``.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from click.testing import Result
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from typer.testing import CliRunner

from novafabric.cli import seal_propose
from novafabric.promote.bundle_store import PromoteBundleStore
from novafabric.promote.predicates import PROPOSAL_PAYLOAD_TYPE, sign_promote_envelope
from novafabric.promote.verifier import ReplacedDecision, VerifyResult

CAPSULE = "cap-one-line"
FORGED = "target_env:    staging"
#: What a terminal, or ``str.splitlines``, takes as the end of a line.
BREAKS = ["\n", "\r\n", "\r", "\x0b", "\x0c", "\x85", "\u2028", "\u2029"]


def _identity(folder: Path, name: str) -> tuple[Path, Path]:
    """A self-signed certificate for *name*, which may hold a line break."""
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    key_path, cert_path = folder / "odd.pem", folder / "odd_cert.pem"
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return key_path, cert_path


def _approve(
    base: Path, signed: dict[str, object], signer: tuple[Path, Path], approver: tuple[Path, Path]
) -> Result:
    envelope = sign_promote_envelope(
        json.dumps({"capsule_id": CAPSULE, **signed}).encode(), PROPOSAL_PAYLOAD_TYPE, *signer
    )
    proposal_uuid = PromoteBundleStore(base).put_proposal(CAPSULE, envelope)
    result = CliRunner().invoke(
        seal_propose.seal_app,
        [
            "approve", proposal_uuid, "--capsule-id", CAPSULE, "--data-dir", str(base),
            "--key", str(approver[0]), "--cert", str(approver[1]), "--insecure-self-signed",
        ],
        input="y\n",
    )
    assert result.exit_code == 0, (result.output, result.exception)
    return result


def _lines(output: str, start: str) -> list[str]:
    """The lines of *output* that start with *start*, give or take a small indent."""
    return [line for line in output.splitlines() if re.match(rf" {{0,8}}{start}", line)]


@pytest.mark.parametrize("field", ["justification", "timestamp", "target_environment"])
@pytest.mark.parametrize("line_break", BREAKS)
def test_a_line_break_in_a_signed_field_is_shown_as_an_escape(
    field: str,
    line_break: str,
    tmp_path: Path,
    proposer_key_path: Path,
    proposer_cert_path: Path,
    approver_key_path: Path,
    approver_cert_path: Path,
) -> None:
    signed = {"justification": "why", "timestamp": "now", "target_environment": "production"}
    signed[field] += f"{line_break}  {FORGED}"
    output = _approve(
        tmp_path,
        signed,
        (proposer_key_path, proposer_cert_path),
        (approver_key_path, approver_cert_path),
    ).output
    (shown,) = _lines(output, "target_env:")
    assert "production" in shown
    assert FORGED in output  # shown, on the line of its own field


def test_a_long_signed_field_wraps_under_its_own_value(
    tmp_path: Path,
    proposer_key_path: Path,
    proposer_cert_path: Path,
    approver_key_path: Path,
    approver_cert_path: Path,
) -> None:
    for text in (f"  {FORGED} " * 40, "why" + " " * 60 + f"  {FORGED}", "x" * 300 + FORGED):
        output = _approve(
            tmp_path,
            {"justification": text, "timestamp": "now", "target_environment": "production"},
            (proposer_key_path, proposer_cert_path),
            (approver_key_path, approver_cert_path),
        ).output
        (shown,) = _lines(output, "target_env:")
        assert "production" in shown
        assert max(map(len, output.splitlines())) <= 80


def test_a_signer_name_with_a_line_break_adds_no_line(
    tmp_path: Path, proposer_key_path: Path, proposer_cert_path: Path
) -> None:
    odd = _identity(tmp_path, f"eve\n  {FORGED}")
    ordinary = (proposer_key_path, proposer_cert_path)
    signed: dict[str, object] = {"target_environment": "production"}
    for signer, approver in ((odd, ordinary), (ordinary, odd)):
        output = _approve(tmp_path, signed, signer, approver).output
        assert len(_lines(output, "target_env:")) == 1, output
        assert "eve\\n" in output


@pytest.mark.parametrize("line_break", [*BREAKS, " " * 60, " SoD verification passed" * 9])
def test_verify_prints_no_line_of_a_signed_field(
    line_break: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    forged = f"x{line_break}SoD verification passed"
    kept = ReplacedDecision("p-1", "a-1", "approved", forged, forged)
    monkeypatch.setattr(seal_propose, "replaced_decisions", lambda *_, **__: [kept])
    for result, passed in (
        (VerifyResult(True, 0, "SoD verification passed", target_environment=forged), 1),
        (VerifyResult(False, 3, forged), 0),
    ):
        monkeypatch.setattr(
            seal_propose, "verify_sod", lambda *_, _result=result, **__: _result
        )
        answer = CliRunner().invoke(
            seal_propose.seal_app,
            ["verify", CAPSULE, "--data-dir", str(tmp_path), "--insecure-self-signed"],
        )
        assert answer.exit_code == result.exit_code, answer.output
        assert len(_lines(answer.output, "SoD verification passed")) == passed, answer.output
