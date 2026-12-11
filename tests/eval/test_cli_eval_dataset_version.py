"""``nova eval dataset-version verify`` CLI smoke (ADR-0154 D4 / NF-226, experimental)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from _help_assert import assert_flag_in_help
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.rsa import generate_private_key
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.eval.integrity.dataset_version import (
    HONESTY_LINE,
    parse_chain,
    sign_entry,
)

runner = CliRunner()

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "dataset-version"
VALID = FIXTURES / "valid" / "chain.json"
SPLIT_SWAP = FIXTURES / "split-swap" / "chain.json"
MALFORMED = FIXTURES / "malformed" / "chain.json"


def _flat(text: str) -> str:
    return " ".join(text.split())


def _pem(public_key: object, path: Path) -> Path:
    path.write_bytes(
        public_key.public_bytes(  # type: ignore[attr-defined]
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
    )
    return path


def _signed_chain(tmp_path: Path) -> tuple[Path, Path]:
    key = Ed25519PrivateKey.generate()
    entries = [sign_entry(e, key, "signer-1") for e in parse_chain(VALID.read_bytes())]
    chain = tmp_path / "signed.json"
    chain.write_text(json.dumps([e.model_dump(mode="json") for e in entries]))
    return chain, _pem(key.public_key(), tmp_path / "signer.pub")


def _verify(*args: str):  # type: ignore[no-untyped-def]
    return runner.invoke(app, ["eval", "dataset-version", "verify", *args])


def test_signed_chain_verifies_exit_0(tmp_path: Path) -> None:
    chain, pub = _signed_chain(tmp_path)
    result = _verify(str(chain), "--public-key", str(pub), "--ref", "v2")
    assert result.exit_code == 0, result.output
    out = _flat(result.output)
    assert "Status: verified (3 entries)" in out
    assert "Head: v3" in out
    assert "Ref v2: entry 1, superseded by v3" in out
    assert _flat(HONESTY_LINE) in out


def test_valid_chain_without_a_key_is_unverified_exit_3() -> None:
    result = _verify(str(VALID))
    assert result.exit_code == 3, result.output
    assert "Status: unverified" in result.output
    assert "Signatures: not checked" in result.output


def test_split_swap_exits_4() -> None:
    result = _verify(str(SPLIT_SWAP))
    assert result.exit_code == 4, result.output
    assert "split_swap:" in result.output


def test_split_swap_json() -> None:
    result = _verify(str(SPLIT_SWAP), "--json")
    assert result.exit_code == 4
    payload = json.loads(result.output)
    assert payload["status"] == "failed"
    assert [f["code"] for f in payload["findings"]] == ["split_swap"]
    assert payload["honesty_line"] == HONESTY_LINE


def test_tampered_signed_chain_exits_4(tmp_path: Path) -> None:
    chain, pub = _signed_chain(tmp_path)
    doc = json.loads(chain.read_text())
    doc[2]["split_hash"] = "sha256:" + "7" * 64
    chain.write_text(json.dumps(doc))
    result = _verify(str(chain), "--public-key", str(pub), "--json")
    assert result.exit_code == 4
    assert [f["code"] for f in json.loads(result.output)["findings"]] == ["bad_signature"]


def test_unresolved_ref_exits_4() -> None:
    result = _verify(str(VALID), "--ref", "v9")
    assert result.exit_code == 4
    assert "ref_unresolved" in result.output


def test_malformed_document_exits_2() -> None:
    result = _verify(str(MALFORMED))
    assert result.exit_code == 2
    assert "invalid chain document" in result.output
    assert result.exception is None or isinstance(result.exception, SystemExit)


def test_missing_document_exits_2(tmp_path: Path) -> None:
    result = _verify(str(tmp_path / "absent.json"))
    assert result.exit_code == 2
    assert "chain document not found" in result.output


def test_non_pem_key_exits_2(tmp_path: Path) -> None:
    bad = tmp_path / "key.pub"
    bad.write_text("not a key")
    result = _verify(str(VALID), "--public-key", str(bad))
    assert result.exit_code == 2
    assert "not a PEM public key" in result.output


def test_non_ed25519_key_exits_2(tmp_path: Path) -> None:
    rsa = generate_private_key(public_exponent=65537, key_size=2048)
    pub = _pem(rsa.public_key(), tmp_path / "rsa.pub")
    result = _verify(str(VALID), "--public-key", str(pub))
    assert result.exit_code == 2
    assert "not an Ed25519 key" in result.output


def test_an_unsupported_key_algorithm_exits_2_not_a_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """UnsupportedAlgorithm is not a ValueError: it escaped the loader's except."""
    from cryptography.exceptions import UnsupportedAlgorithm

    def _raise(_data: bytes) -> object:
        raise UnsupportedAlgorithm("unsupported key type")

    monkeypatch.setattr(serialization, "load_pem_public_key", _raise)
    pub = tmp_path / "key.pub"
    pub.write_text("-----BEGIN PUBLIC KEY-----\nAA==\n-----END PUBLIC KEY-----\n")
    result = _verify(str(VALID), "--public-key", str(pub))
    assert isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == 2, result.output
    assert "not an Ed25519 key" in result.output


def test_a_pem_key_with_an_unknown_algorithm_oid_exits_2(tmp_path: Path) -> None:
    """A real SubjectPublicKeyInfo naming OID 1.2.3.4 (no library supports it)."""
    import base64

    # SEQUENCE { SEQUENCE { OID 1.2.3.4 }, BIT STRING 00 01 }
    der = bytes.fromhex("300b" "3005" "06032a0304" "03020001")
    pub = tmp_path / "unknown.pub"
    pub.write_text(
        "-----BEGIN PUBLIC KEY-----\n"
        + base64.b64encode(der).decode("ascii")
        + "\n-----END PUBLIC KEY-----\n"
    )
    result = _verify(str(VALID), "--public-key", str(pub))
    assert isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == 2, result.output


def test_help_renders() -> None:
    result = runner.invoke(app, ["eval", "dataset-version", "verify", "--help"])
    assert result.exit_code == 0
    assert_flag_in_help(result, "--public-key")
