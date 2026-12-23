"""``nova ledger verify`` names the streams its OK says nothing about.

A checkpoint signs a head per ``.jsonl`` stream that existed when it was anchored.
A stream added afterwards is checked by nothing, so an OK must say so.
"""

from __future__ import annotations

from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from typer.testing import CliRunner

from novafabric.cli.main import app


def _anchored(tmp_path: Path) -> tuple[Path, list[str]]:
    capsule = tmp_path / "cap"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text("run_id: cap\n")
    (capsule / "tool-calls.jsonl").write_text('{"a":1}\n')
    key = Ed25519PrivateKey.generate()
    private = tmp_path / "ledger.pem"
    private.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    public = tmp_path / "ledger.pub.pem"
    public.write_bytes(
        key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
    )
    done = CliRunner().invoke(app, ["ledger", "anchor", str(capsule), "--key", str(private)])
    assert done.exit_code == 0, done.output
    return capsule, ["ledger", "verify", str(capsule), "--pubkey", str(public)]


def test_a_fully_covered_ledger_has_no_note(tmp_path: Path) -> None:
    _, verify = _anchored(tmp_path)

    done = CliRunner().invoke(app, verify)

    assert done.exit_code == 0, done.output
    assert "not covered" not in done.output


def test_a_stream_added_after_anchoring_is_named(tmp_path: Path) -> None:
    capsule, verify = _anchored(tmp_path)
    (capsule / "approvals.jsonl").write_text('{"approved":true}\n')

    done = CliRunner().invoke(app, verify)

    said = " ".join(done.output.split())
    assert done.exit_code == 0, done.output  # reported, not a new failure
    assert "not covered by the checkpoint (1), so not verified: approvals.jsonl" in said
