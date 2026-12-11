"""A23 for criterion bindings: never True, never signed, for what was not checked.

* ``verify_binding`` returned True for a ``satisfied`` binding with no evidence
  refs: the loop over refs ran zero times.
* ``attest_bindings`` signed ``sha256(b"")`` as the subject digest of a capsule
  with no ``capsule.yaml``, a digest of a file that was never read.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from novafabric._capsule_fs import CapsuleRequiredFileError
from novafabric.evidence.binding import (
    BindingSubjectMissingError,
    CriterionBinding,
    EvidenceRef,
    attest_bindings,
    verify_binding,
)


class _Signer:
    keyid = "test"

    def sign(self, data: bytes) -> bytes:
        return b"sig"


def _capsule(tmp_path: Path, *, manifest: bool = True) -> Path:
    cap = tmp_path / "cap"
    cap.mkdir()
    if manifest:
        (cap / "capsule.yaml").write_text("run_id: r1\n")
    (cap / "model-calls.jsonl").write_text("{}\n")
    return cap


def _ref(cap: Path) -> EvidenceRef:
    digest = hashlib.sha256((cap / "model-calls.jsonl").read_bytes()).hexdigest()
    return EvidenceRef(path="model-calls.jsonl", sha256=digest)


@pytest.mark.parametrize("status", ["satisfied", "partial"])
def test_a_status_claiming_evidence_with_no_refs_does_not_verify(
    tmp_path: Path, status: str
) -> None:
    cap = _capsule(tmp_path)
    binding = CriterionBinding(criterion_id="C1", binding_status=status, evidence_refs=[])
    assert verify_binding(cap, binding) is False


def test_an_unsatisfied_binding_with_no_refs_still_verifies(tmp_path: Path) -> None:
    cap = _capsule(tmp_path)
    binding = CriterionBinding(criterion_id="C1", binding_status="unsatisfied")
    assert verify_binding(cap, binding) is True


def test_a_satisfied_binding_with_a_matching_ref_still_verifies(tmp_path: Path) -> None:
    cap = _capsule(tmp_path)
    binding = CriterionBinding(
        criterion_id="C1", binding_status="satisfied", evidence_refs=[_ref(cap)]
    )
    assert verify_binding(cap, binding) is True


def test_attest_refuses_a_capsule_without_capsule_yaml(tmp_path: Path) -> None:
    cap = _capsule(tmp_path, manifest=False)
    with pytest.raises(BindingSubjectMissingError, match="capsule.yaml missing: nothing to bind"):
        attest_bindings(cap, "r1", [], _Signer())


def test_the_refusal_is_a_file_not_found_error(tmp_path: Path) -> None:
    cap = _capsule(tmp_path, manifest=False)
    with pytest.raises(FileNotFoundError):
        attest_bindings(cap, "r1", [], _Signer())


def test_attest_refuses_a_symlinked_capsule_yaml(tmp_path: Path) -> None:
    cap = _capsule(tmp_path, manifest=False)
    outside = tmp_path / "elsewhere.yaml"
    outside.write_text("run_id: r1\n")
    (cap / "capsule.yaml").symlink_to(outside)
    with pytest.raises(CapsuleRequiredFileError):
        attest_bindings(cap, "r1", [], _Signer())


def test_attest_signs_the_manifest_digest(tmp_path: Path) -> None:
    import base64
    import json

    cap = _capsule(tmp_path)
    envelope = attest_bindings(cap, "r1", [], _Signer())
    statement = json.loads(base64.b64decode(envelope["payload"]))
    digest = statement["subject"][0]["digest"]["sha256"]
    assert digest == hashlib.sha256(b"run_id: r1\n").hexdigest()
    assert digest != hashlib.sha256(b"").hexdigest()
