"""A receipt the secret scan redacted still verifies; one that was bad stays bad."""

from __future__ import annotations

import json
from pathlib import Path

from novafabric.capsule.ulid_util import new_ulid
from novafabric.capture.secrets import SecretScannerV0
from novafabric.energy._receipt import ActionRef, EnergyReceipt, unavailable_receipt
from novafabric.energy._seal import receipt_integrity_errors

REF = "energy-receipts.jsonl"
# Built from two pieces, so that the source holds no key shape.
SECRET = "ghp_" + "Ab1x" * 9


def _receipt(node_id: str) -> EnergyReceipt:
    return unavailable_receipt(
        action_ref=ActionRef(kind="model_call", id=new_ulid()),
        run_id=new_ulid(),
        capsule_id=new_ulid(),
        node_id=node_id,
    )


def _scan(capsule: Path, *records: dict[str, object]) -> list[str]:
    (capsule / REF).write_text("".join(json.dumps(r) + "\n" for r in records))
    SecretScannerV0(capsule, new_ulid()).scan_and_redact_refs([(REF, "capsule-file")])
    return (capsule / REF).read_text().splitlines()


def test_a_redacted_receipt_gets_the_hash_of_what_is_left(tmp_path: Path) -> None:
    changed, untouched = _receipt(f"node {SECRET}"), _receipt("n2")

    lines = _scan(tmp_path, changed.to_record(), untouched.to_record())

    assert SECRET not in "".join(lines)
    after = EnergyReceipt.model_validate(json.loads(lines[0]))
    assert after.payload_hash != changed.payload_hash
    assert receipt_integrity_errors(after) == []
    assert lines[1] == json.dumps(untouched.to_record())


def test_a_receipt_that_did_not_verify_keeps_its_hash(tmp_path: Path) -> None:
    record = _receipt(f"node {SECRET}").to_record()
    record["payload_hash"] = "sha256:" + "0" * 64

    [line] = _scan(tmp_path, record)

    assert SECRET not in line
    assert json.loads(line)["payload_hash"] == "sha256:" + "0" * 64
