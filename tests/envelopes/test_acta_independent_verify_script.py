"""``scripts/acta_independent_verify.py``: what it accepts as a pass, without Node or network.

NovaFabric's own check stands in for the third-party verifier here, so these tests say
nothing about interoperability; only a run of the script does.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from novafabric.envelopes.acta import ActaError, verify_receipt

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "acta_independent_verify.py"


def _script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("acta_independent_verify", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _own_check(receipt: bytes, key_hex: str) -> tuple[int, dict[str, Any]]:
    pem = Ed25519PublicKey.from_public_bytes(bytes.fromhex(key_hex)).public_bytes(
        Encoding.PEM, PublicFormat.SubjectPublicKeyInfo
    )
    try:
        verify_receipt(receipt, public_pem=pem)
    except ActaError as exc:
        return 1, {"valid": False, "error": str(exc)}
    return 0, {"valid": True, "outcome": "valid"}


def _receipt(
    script: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[bytes, str, str]:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "home" / "audit.jsonl"))
    made: tuple[bytes, str, str] = script.make_receipt(tmp_path)
    return made


def test_a_correct_verifier_passes_and_every_change_is_tried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _script()
    lines = script.check_receipt(_own_check, *_receipt(script, tmp_path, monkeypatch))
    assert [line.split(" (")[0] for line in lines] == [
        "accepted: the receipt",
        "refused: changed payload",
        "refused: changed signature",
        "refused: changed kid",
        "refused: another key",
    ]


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        ((0, {"valid": True}), "changed payload was not refused"),  # accepts anything
        ((1, {"valid": False}), "the receipt was not accepted"),  # refuses anything
        ((0, {"valid": False}), "the receipt was not accepted"),  # exit code and result differ
    ],
)
def test_a_verifier_that_cannot_tell_receipts_apart_fails(
    answer: tuple[int, dict[str, Any]], message: str
) -> None:
    script = _script()
    receipt = json.dumps(
        {"payload": {"bundle_sha256": "ab"}, "signature": {"kid": "k", "sig": "0" * 128}}
    ).encode()
    with pytest.raises(script.CheckError, match=message):
        script.check_receipt(lambda _receipt, _key: answer, receipt, "k1", "k2")


def test_undecided_is_not_a_refusal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = _script()

    def undecided(receipt: bytes, key: str) -> tuple[int, dict[str, Any]]:
        code, result = _own_check(receipt, key)
        return (2 if code else 0), result

    with pytest.raises(script.CheckError, match="was not refused: exit 2"):
        script.check_receipt(undecided, *_receipt(script, tmp_path, monkeypatch))


def test_an_archive_that_is_not_the_pinned_one_is_never_unpacked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _script()
    monkeypatch.setattr(script, "_download", lambda _name, _version: b"something else")
    with pytest.raises(script.CheckError, match="is not the pinned"):
        script.install(tmp_path / "tool")
    assert not (tmp_path / "tool").exists()
