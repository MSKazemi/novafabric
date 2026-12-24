"""A damaged or half-written ledger file yields a verdict, never a traceback."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.ledger import ledger_app
from novafabric.evidence.signing import LocalSigner, generate_keypair, verify_with_pem
from novafabric.trust.ledger._anchor import anchor_capsule
from novafabric.trust.ledger._verify import LedgerExit, verify_ledger

_CHAIN = ".ledger/model-calls.chain.json"
_CHECKPOINT = ".ledger/checkpoint.json"


@pytest.fixture()
def signer(tmp_path: Path) -> LocalSigner:
    priv, _ = generate_keypair(tmp_path / "keys")
    return LocalSigner(priv)


@pytest.fixture()
def capsule(tmp_path: Path, signer: LocalSigner) -> Path:
    path = tmp_path / "01HXAY7M5JZ8R7K4P9DPBYK2WX"
    path.mkdir()
    (path / "capsule.yaml").write_text("run_id: x\n")
    (path / "model-calls.jsonl").write_text('{"n": 0}\n{"n": 1}\n')
    anchor_capsule(path, signer)
    return path


@pytest.mark.parametrize(
    "content",
    [
        b'[{"seq": 0, "prev_',
        b'{"a": 1}',
        b"[1]",
        b"7",
        b"[{}]",
        b'[{"seq": "0", "prev_hash": "", "link_hash": "x"}]',
        b"\xff\xfe",
    ],
)
def test_damaged_chain_is_tamper(capsule: Path, content: bytes) -> None:
    (capsule / _CHAIN).write_bytes(content)

    result = CliRunner().invoke(ledger_app, ["verify", str(capsule)])
    assert isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == 3
    assert verify_ledger(capsule).exit is LedgerExit.TAMPER

    status = CliRunner().invoke(ledger_app, ["status", str(capsule), "--format", "json"])
    assert status.exception is None, status.exception
    assert json.loads(status.stdout)["streams"][0]["status"] == "tamper"


@pytest.mark.parametrize("content", ["[]", "1", '"x"', "null", '{"streams": ['])
def test_non_object_checkpoint_is_no_checkpoint(capsule: Path, content: str) -> None:
    (capsule / _CHECKPOINT).write_text(content)

    result = CliRunner().invoke(ledger_app, ["verify", str(capsule)])
    assert isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == 10


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("streams", None),
        ("streams", 5),
        ("streams", "abc"),
        ("streams", {}),
        ("streams", []),
        ("streams", [1]),
        ("streams", [{}]),
        ("streams", [{"stream": "model-calls", "head_link_hash": "x", "record_count": "n"}]),
        ("streams", [{"stream": "model-calls", "head_link_hash": "x", "record_count": 1e999}]),
        ("identity", []),
        ("identity", {"epoch": "later"}),
        ("identity", {"epoch": None}),
    ],
)
def test_malformed_checkpoint_field_is_tamper(
    capsule: Path, field: str, value: object
) -> None:
    path = capsule / _CHECKPOINT
    checkpoint = json.loads(path.read_text())
    checkpoint[field] = value
    path.write_text(json.dumps(checkpoint))

    assert verify_ledger(capsule).exit is LedgerExit.TAMPER


@pytest.mark.parametrize(
    ("field", "value", "expected"),
    [
        ("anchor", "x", LedgerExit.ANCHOR_MISMATCH),
        ("signature", 5, LedgerExit.ANCHOR_MISMATCH),
    ],
)
def test_malformed_anchor_or_signature(
    capsule: Path, field: str, value: object, expected: LedgerExit
) -> None:
    path = capsule / _CHECKPOINT
    checkpoint = json.loads(path.read_text())
    checkpoint["anchor"]["method"] = "tsa"
    checkpoint[field] = value
    path.write_text(json.dumps(checkpoint))

    assert verify_ledger(capsule).exit is expected


@pytest.mark.parametrize("damage", ["signature-not-object", "no-capsule-id"])
def test_unverifiable_signature_is_bad_signature(
    capsule: Path, signer: LocalSigner, damage: str
) -> None:
    path = capsule / _CHECKPOINT
    checkpoint = json.loads(path.read_text())
    if damage == "signature-not-object":
        checkpoint["signature"] = 5
    else:
        del checkpoint["capsule_id"]
    path.write_text(json.dumps(checkpoint))

    verdict = verify_ledger(
        capsule, None, lambda pae, sig: verify_with_pem(signer.public_pem, pae, sig)
    )
    assert verdict.exit is LedgerExit.BAD_SIGNATURE


def test_interrupted_write_keeps_the_previous_files(
    capsule: Path, signer: LocalSigner, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = {p.name: p.read_bytes() for p in (capsule / ".ledger").iterdir()}

    def _crash(*args: object, **kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", _crash)
    with pytest.raises(OSError, match="disk full"):
        anchor_capsule(capsule, signer)

    assert {p.name: p.read_bytes() for p in (capsule / ".ledger").iterdir()} == before


@pytest.mark.parametrize("anchored", ["sha256:" + "0" * 64, None], ids=["wrong", "missing"])
def test_a_local_anchor_value_is_checked(capsule: Path, anchored: str | None) -> None:
    assert verify_ledger(capsule).exit is LedgerExit.OK  # as anchor_capsule wrote it
    path = capsule / _CHECKPOINT
    checkpoint = json.loads(path.read_text())
    assert checkpoint["anchor"]["method"] == "none"
    if anchored is None:
        del checkpoint["anchor"]["anchored_value"]
    else:
        checkpoint["anchor"]["anchored_value"] = anchored
    path.write_text(json.dumps(checkpoint))

    assert verify_ledger(capsule).exit is LedgerExit.ANCHOR_MISMATCH
