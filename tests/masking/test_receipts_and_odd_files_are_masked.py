"""Files the masking steps have to take care with.

An energy receipt carries a hash of itself, so masking one has to keep it verifiable.
A workload can also use the name of NovaFabric's redaction manifest, or leave a folder
read-only; neither may keep a file from the maskers.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from novafabric._capsule_fs import replace_capsule_file
from novafabric.energy._receipt import (
    ActionKind,
    ActionRef,
    EnergyReceipt,
    MeasurementSource,
    declared_receipt,
)
from novafabric.energy._seal import receipt_integrity_errors
from novafabric.masking import MaskerSpec, MaskingPipeline, _pipeline
from novafabric.masking._registry import LoadedMasker
from novafabric.masking.examples import EmailMasker
from novafabric.pii.capture_stage import ChainedCaptureStages, SubjectEnvelopeStage
from novafabric.pii.dek.store import DEKStore

EMAIL = "alice.smith@example.com"
RUN_ID = "01HXAY7M5JZ8R7K4P9DPBYK2T2"
RECEIPTS = "energy-receipts.jsonl"


class _Broken:
    masker_id = "broken"
    masker_version = "1"
    pattern_ids = ("any",)

    def mask(self, field: Any, value: str, context: Any) -> str:
        raise RuntimeError("masker bug")


def _masker(masker: Any = None, **spec: Any) -> MaskingPipeline:
    chosen: Any = masker or EmailMasker()
    return MaskingPipeline(
        [LoadedMasker(masker=chosen, spec=MaskerSpec(id=chosen.masker_id, **spec))]
    )


def _stage(tmp_path: Path) -> SubjectEnvelopeStage:
    return SubjectEnvelopeStage(
        EMAIL, pepper=b"pepper", dek_store_factory=lambda: DEKStore(tmp_path / "dek.db")
    )


def _capsule(tmp_path: Path) -> Path:
    capsule = tmp_path / RUN_ID
    capsule.mkdir()
    return capsule


def _receipt(action_id: str = EMAIL) -> EnergyReceipt:
    return declared_receipt(
        action_ref=ActionRef(kind=ActionKind.JOB_STEP, id=action_id),
        run_id=RUN_ID,
        capsule_id=f"capsule:{RUN_ID}",
        node_id=f"node of {EMAIL}",
        declared_joules=12.5,
        source=MeasurementSource.DECLARED_TDP,
    )


def _write_receipts(capsule: Path, *records: dict[str, Any]) -> None:
    (capsule / RECEIPTS).write_text("".join(json.dumps(r) + "\n" for r in records))


def _read_receipts(capsule: Path) -> list[EnergyReceipt]:
    lines = (capsule / RECEIPTS).read_text().splitlines()
    return [EnergyReceipt.model_validate(json.loads(line)) for line in lines]


@pytest.mark.parametrize("step", ["masker", "pii-subject"])
def test_a_masked_receipt_still_verifies(tmp_path: Path, step: str) -> None:
    capsule = _capsule(tmp_path)
    original = _receipt()
    _write_receipts(capsule, original.to_record())
    stage = _masker() if step == "masker" else _stage(tmp_path)

    stage.run(capsule, run_id=RUN_ID)

    assert EMAIL not in (capsule / RECEIPTS).read_text()
    (receipt,) = _read_receipts(capsule)
    assert receipt_integrity_errors(receipt) == []
    assert receipt.payload_hash != original.payload_hash
    assert receipt.measured_joules == 12.5
    assert (receipt.run_id, receipt.generated_at) == (RUN_ID, original.generated_at)


@pytest.mark.parametrize("step", ["masker", "pii-subject"])
def test_a_bad_receipt_stays_bad(tmp_path: Path, step: str) -> None:
    capsule = _capsule(tmp_path)
    tampered = _receipt().to_record() | {"measured_joules": 1.0}
    unhashed = _receipt().to_record() | {"payload_hash": ""}
    _write_receipts(capsule, tampered, unhashed)
    stage = _masker() if step == "masker" else _stage(tmp_path)

    stage.run(capsule, run_id=RUN_ID)

    assert EMAIL not in (capsule / RECEIPTS).read_text()
    first, second = _read_receipts(capsule)
    assert first.payload_hash == tampered["payload_hash"]
    assert receipt_integrity_errors(first) and receipt_integrity_errors(second)
    assert second.payload_hash == ""


@pytest.mark.parametrize("on_error", ["redact", "drop"])
def test_a_receipt_stays_valid_when_a_masker_fails(tmp_path: Path, on_error: str) -> None:
    capsule = _capsule(tmp_path)
    _write_receipts(capsule, _receipt().to_record())

    _findings, errors = _masker(_Broken(), on_error=on_error).run(capsule, run_id=RUN_ID)

    assert errors and {e["action_taken"] for e in errors} == {on_error}
    assert EMAIL not in (capsule / RECEIPTS).read_text()
    (receipt,) = _read_receipts(capsule)
    assert receipt_integrity_errors(receipt) == []


def test_a_failed_masking_step_keeps_the_receipt_figures(tmp_path: Path) -> None:
    class _Step:
        def run(self, *args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("step bug")

    capsule = _capsule(tmp_path)
    _write_receipts(capsule, _receipt().to_record())
    with (capsule / RECEIPTS).open("a") as handle:
        handle.write(f"not a receipt: {EMAIL}\n")

    _pipeline.run_or_withhold(_Step(), capsule, RUN_ID)

    first, second = (capsule / RECEIPTS).read_text().splitlines()
    receipt = EnergyReceipt.model_validate(json.loads(first))
    assert receipt_integrity_errors(receipt) == []
    assert receipt.measured_joules == 12.5
    assert EMAIL not in first + second
    assert second.startswith("[novafabric: line withheld")


def test_a_workload_file_named_like_the_redaction_manifest_is_masked(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    (capsule / "redaction_manifest.json").write_text(f'{{"to": "{EMAIL}"}}\n')

    _masker().run(capsule, run_id=RUN_ID)

    assert EMAIL not in (capsule / "redaction_manifest.json").read_text()


def test_the_redaction_manifest_of_the_subject_stage_is_left_alone(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    (capsule / "job.log").write_text(f"mail {EMAIL}\n")
    _stage(tmp_path).run(capsule, run_id=RUN_ID)
    written = (capsule / "redaction_manifest.json").read_bytes()

    _pipeline.withhold_streams(capsule)

    assert (capsule / "redaction_manifest.json").read_bytes() == written
    assert (capsule / "job.log").read_text().startswith("[novafabric: job.log withheld")


@pytest.mark.parametrize("step", ["masker", "pii-subject"])
def test_a_read_only_folder_is_masked_and_keeps_its_mode(tmp_path: Path, step: str) -> None:
    capsule = _capsule(tmp_path)
    folder = capsule / "a-read-only"
    folder.mkdir()
    (folder / "notes.txt").write_text(f"mail {EMAIL}\n")
    (capsule / "z-later.log").write_text(f"mail {EMAIL}\n")
    folder.chmod(0o500)
    stage = _masker() if step == "masker" else _stage(tmp_path)
    try:
        stage.run(capsule, run_id=RUN_ID)

        assert folder.stat().st_mode & 0o777 == 0o500
        assert EMAIL not in (folder / "notes.txt").read_text()
        assert EMAIL not in (capsule / "z-later.log").read_text()
    finally:
        folder.chmod(0o700)


@pytest.mark.parametrize("how", ["run", "withhold", "chained"])
def test_a_file_that_cannot_be_changed_does_not_stop_the_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    capsule = _capsule(tmp_path)
    (capsule / "a-stuck.log").write_text(f"mail {EMAIL}\n")
    (capsule / "z-later.log").write_text(f"mail {EMAIL}\n")

    def refusing(root: Path, rel: str, data: Any, **kwargs: Any) -> None:
        if os.fspath(rel) == "a-stuck.log":
            raise PermissionError("another owner's")
        replace_capsule_file(root, rel, data, **kwargs)

    monkeypatch.setattr(_pipeline, "replace_capsule_file", refusing)
    monkeypatch.setattr(_pipeline, "_removed", lambda _root, _name: False)

    with pytest.raises(_pipeline.UnmaskedFileError) as raised:
        if how == "run":
            _pipeline.run_or_withhold(_masker(), capsule, RUN_ID)
        elif how == "chained":
            _pipeline.run_or_withhold(ChainedCaptureStages([_masker()]), capsule, RUN_ID)
        else:
            _pipeline.withhold_streams(capsule)

    assert raised.value.refs == ["a-stuck.log"]
    later = (capsule / "z-later.log").read_text()
    assert EMAIL not in later
    # Masked, not withheld with everything else by the fallback for a failed step.
    assert how == "withhold" or later == "mail [MASKED:email]\n"
