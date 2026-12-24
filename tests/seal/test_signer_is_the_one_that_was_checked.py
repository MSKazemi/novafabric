"""The signer a report names is the one whose certificate chain was checked.

One manifest can be sealed twice, by two signers. If the seal is replaced while it is
being checked, the answer must be about one of the two, never a mix.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from novafabric.trust.novaseal import KeyConfig, NovaSeal, capsule_verify

from ._x509_pki import Node, Pki, make_pki

MANIFEST = {"run_id": "two-signers-001", "status": "success"}


def _seal(folder: Path, signer: Node) -> Path:
    """A complete seal of MANIFEST by *signer*, in *folder*."""
    folder.mkdir()
    key, cert = folder.with_suffix(".key"), folder.with_suffix(".crt")
    key.write_bytes(signer.key_pem)
    cert.write_bytes(signer.cert_pem)
    sealer = NovaSeal(
        config=KeyConfig(profile="local", key_path=str(key), cert_path=str(cert)),
        tsa_url="",
        db_path=str(folder.with_suffix(".db")),
    )
    bundle = sealer.seal(MANIFEST)
    (folder / "manifest.dsse").write_bytes(bundle.dsse_envelope)
    (folder / "manifest.dsse.tsr").write_bytes(bundle.tsr)
    (folder / "log-entry.json").write_text(json.dumps(bundle.log_entry), encoding="utf-8")
    return folder


class _Capsule:
    def __init__(self, work: Path) -> None:
        self.trusted: Pki = make_pki("trusted")
        self.seals = {
            "trusted": _seal(work / "trusted", self.trusted.leaf),
            "other": _seal(work / "other", make_pki("other").leaf),
        }
        self.ca = work / "ca.pem"
        self.ca.write_bytes(self.trusted.root.cert_pem + self.trusted.intermediate.cert_pem)
        self.path = work / "capsule"
        self.path.mkdir()

    def put(self, who: str) -> None:
        shutil.rmtree(self.path / ".seal", ignore_errors=True)
        shutil.copytree(self.seals[who], self.path / ".seal")

    def verify(self) -> capsule_verify.CapsuleVerification:
        return capsule_verify.verify_capsule(self.path, None, ca_bundle=self.ca)


@pytest.fixture()
def capsule(tmp_path: Path) -> _Capsule:
    return _Capsule(tmp_path)


def test_each_seal_alone(capsule: _Capsule) -> None:
    capsule.put("trusted")
    good = capsule.verify()
    assert good.valid, good.all_errors()
    assert good.result.signer_subject == "CN=trusted-signer"
    assert good.result.ca_chain_ok

    capsule.put("other")
    bad = capsule.verify()
    assert not bad.valid
    assert (bad.result.signer_subject, bad.result.ca_chain_ok) == ("CN=other-signer", False)


@pytest.mark.parametrize(("before", "during"), [("trusted", "other"), ("other", "trusted")])
def test_a_seal_of_another_signer_put_in_during_the_check(
    capsule: _Capsule, monkeypatch: pytest.MonkeyPatch, before: str, during: str
) -> None:
    real = capsule_verify.verify_seal_dir

    def swapped(*args: Any, **kwargs: Any) -> Any:
        capsule.put(during)
        try:
            return real(*args, **kwargs)
        finally:
            capsule.put(before)

    capsule.put(before)
    monkeypatch.setattr(capsule_verify, "verify_seal_dir", swapped)
    report = capsule.verify()

    # What is said about the signer is all about the seal whose signature was checked.
    assert report.result.signature_ok
    assert report.result.signer_subject == f"CN={during}-signer"
    trusted = during == "trusted"
    assert report.chain_check is not None
    assert report.chain_check.ok is report.result.ca_chain_ok is trusted
    assert (report.result.identity_trust == "ca-anchored") is trusted
    # And the capsule does not pass: it changed.
    assert not report.valid
    assert capsule_verify.SEAL_CHANGED_ERROR in report.errors


def test_a_seal_that_does_not_change_is_not_called_changed(capsule: _Capsule) -> None:
    capsule.put("trusted")
    (capsule.path / ".seal" / "manifest.dsse").write_bytes(b"not an envelope")
    broken = capsule.verify()
    (capsule.path / ".seal" / "manifest.dsse").unlink()
    missing = capsule.verify()
    for report in (broken, missing):
        assert not report.valid
        assert capsule_verify.SEAL_CHANGED_ERROR not in report.errors
