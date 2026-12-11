"""A malformed ``.seal/`` file fails verification; it never raises out of it.

``verify_capsule`` promises to raise nothing for a malformed capsule, and
``verify_seal_dir`` reports every failure in its result. Three inputs escaped both:

* ``log-entry.json`` with a ``leaf_index`` (or ``tree_size``) of 2**63 or more: it
  parsed, passed the ``>= 0`` check and reached the local Merkle log, where SQLite
  raised ``OverflowError`` ("Python int too large to convert to SQLite INTEGER");
* a ``log-entry.json`` or ``manifest.dsse`` holding an integer longer than Python
  converts (a plain ``ValueError``, not ``JSONDecodeError``) or nested deeper than the
  JSON decoder allows (``RecursionError``): only ``JSONDecodeError`` was caught;
* the same envelope given to the CA-bundle signer check.

``nova verify`` then crashed with a traceback. Each is now a failed check with a
reason.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from novafabric.trust.novaseal import (
    LOG_INCLUSION_FAILED,
    LOG_INCLUSION_LOCAL,
    LOG_INCLUSION_NOT_CHECKED,
    KeyConfig,
    NovaSeal,
    VerificationResult,
    verify_seal_dir,
)
from novafabric.trust.novaseal.capsule_verify import verify_capsule
from novafabric.trust.novaseal.merkle import MerkleLog

from ._x509_pki import make_pki

_DEEP = 100_000  # far past any JSON decoder's nesting limit
_LONG_INT = "9" * 5000  # past Python's 4300-digit int conversion limit


@pytest.fixture()
def sealed(tmp_path: Path) -> tuple[Path, Path, Path]:
    """A real seal whose entry is in a local log: ``(capsule_dir, merkle_db, root_pem)``."""
    pki = make_pki("seal-malformed")
    key_path, cert_path = tmp_path / "seal.key", tmp_path / "seal.crt"
    key_path.write_bytes(pki.leaf.key_pem)
    cert_path.write_bytes(pki.leaf.cert_pem)
    db = tmp_path / "merkle.db"
    seal = NovaSeal(
        config=KeyConfig(profile="local", key_path=str(key_path), cert_path=str(cert_path)),
        tsa_url="",
        db_path=str(db),
    )
    bundle = seal.seal({"run_id": "seal-malformed-001", "status": "success"})
    seal.__dict__["_merkle"].close()
    seal_dir = tmp_path / "capsule" / ".seal"
    seal_dir.mkdir(parents=True)
    (seal_dir / "manifest.dsse").write_bytes(bundle.dsse_envelope)
    (seal_dir / "log-entry.json").write_text(json.dumps(bundle.log_entry), encoding="utf-8")
    root_pem = tmp_path / "root.pem"
    root_pem.write_bytes(pki.root.cert_pem)
    return seal_dir.parent, db, root_pem


def _rewrite_log_entry(capsule: Path, **changes: object) -> None:
    """Edit ``log-entry.json``; dropping the carried proof sends it to the local log."""
    path = capsule / ".seal" / "log-entry.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    for key in ("inclusion_proof", "root_hash", "tree_size"):
        record.pop(key, None)
    record.update(changes)
    path.write_text(json.dumps(record), encoding="utf-8")


def _verify_with_log(capsule: Path, db: Path) -> VerificationResult:
    log = MerkleLog(db)
    try:
        return verify_seal_dir(capsule / ".seal", merkle_log=log)
    finally:
        log.close()


# ---------------------------------------------------------------------------
# Control: the untouched seal verifies against its log
# ---------------------------------------------------------------------------


def test_untouched_seal_verifies_against_the_local_log(
    sealed: tuple[Path, Path, Path],
) -> None:
    capsule, db, _ = sealed
    result = _verify_with_log(capsule, db)
    assert result.valid, result.errors
    assert result.log_inclusion == LOG_INCLUSION_LOCAL


# ---------------------------------------------------------------------------
# leaf_index / tree_size beyond any log
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("leaf_index", [2**63 - 1, 2**63, 2**64, 10**30])
def test_leaf_index_past_any_log_fails_instead_of_raising(
    sealed: tuple[Path, Path, Path], leaf_index: int
) -> None:
    capsule, db, _ = sealed
    _rewrite_log_entry(capsule, leaf_index=leaf_index)
    result = _verify_with_log(capsule, db)
    assert result.valid is False
    assert result.log_inclusion == LOG_INCLUSION_FAILED
    assert any("malformed leaf_index" in e for e in result.errors), result.errors


def test_largest_storable_leaf_index_still_parses(sealed: tuple[Path, Path, Path]) -> None:
    """The bound is the log's own: 2**63 - 2 is a position a log could hold."""
    capsule, _, _ = sealed
    _rewrite_log_entry(capsule, leaf_index=2**63 - 2)
    result = verify_seal_dir(capsule / ".seal")  # no log: nothing to look it up in
    assert not any("malformed" in e for e in result.errors), result.errors
    assert result.log_inclusion == LOG_INCLUSION_NOT_CHECKED


@pytest.mark.parametrize("tree_size", [2**63, 2**64])
def test_tree_size_past_any_log_fails_instead_of_raising(
    sealed: tuple[Path, Path, Path], tree_size: int
) -> None:
    capsule, db, _ = sealed
    _rewrite_log_entry(capsule, tree_size=tree_size, root_hash="00" * 32)
    result = _verify_with_log(capsule, db)
    assert result.valid is False
    assert result.log_inclusion == LOG_INCLUSION_FAILED
    assert any("malformed tree_size" in e for e in result.errors), result.errors


# ---------------------------------------------------------------------------
# log-entry.json that json.loads rejects with something other than JSONDecodeError
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        '{"leaf_index": ' + _LONG_INT + "}",
        "[" * _DEEP + "]" * _DEEP,
        '{"entry": ' + "[" * _DEEP + "]" * _DEEP + "}",
    ],
    ids=["integer-too-long", "nested-array", "nested-entry"],
)
def test_undecodable_log_entry_fails_instead_of_raising(
    sealed: tuple[Path, Path, Path], text: str
) -> None:
    capsule, db, _ = sealed
    (capsule / ".seal" / "log-entry.json").write_text(text, encoding="utf-8")
    result = _verify_with_log(capsule, db)
    assert result.valid is False
    assert result.log_inclusion == LOG_INCLUSION_FAILED
    report = verify_capsule(capsule)  # reads log-entry.json for the capsule id too
    assert report.valid is False
    assert report.log_entry_capsule_id == ""


# ---------------------------------------------------------------------------
# manifest.dsse that json.loads rejects with something other than JSONDecodeError
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "envelope",
    [
        b'{"payload": "", "payloadType": "x", "n": ' + _LONG_INT.encode() + b"}",
        b"[" * _DEEP + b"]" * _DEEP,
    ],
    ids=["integer-too-long", "nested-array"],
)
def test_undecodable_envelope_fails_the_signature_check(
    sealed: tuple[Path, Path, Path], envelope: bytes
) -> None:
    capsule, _, root_pem = sealed
    (capsule / ".seal" / "manifest.dsse").write_bytes(envelope)
    result = verify_seal_dir(capsule / ".seal")
    assert result.signature_ok is False
    assert result.valid is False
    assert any("not valid JSON" in e for e in result.errors), result.errors

    # The CA-bundle signer check parses the same envelope.
    report = verify_capsule(capsule, ca_bundle=root_pem)
    assert report.valid is False
    assert report.chain_check is not None and report.chain_check.ok is False
    assert "not valid JSON" in report.chain_check.reason
