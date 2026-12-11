"""The post-workload sweep says when part of the capsule tree went unchecked (A64).

A directory the capture user could not open, list or search was skipped without
a word, and the report still read as untampered. A directory that could be
listed but not searched (``r`` without ``x``) raised ``PermissionError`` out of
:func:`inspect_capsule_after_workload`, which promises never to raise for what it
finds. Both are now recorded in ``TamperReport.not_swept``: the verdict is
``partial`` (a warning recorded as ``metadata.capture_sweep_partial``), never
``untampered``, and never ``tampered`` for that alone (a ``0700`` directory under
another uid is ordinary workload output).
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.tamper import (
    SWEEP_PARTIAL_METADATA_KEY,
    TAMPER_METADATA_KEY,
    TamperFinding,
    TamperReport,
    inspect_capsule_after_workload,
    record_tamper_in_manifest,
    sweep_partial_message,
    tamper_message,
)

pytestmark = pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0,
    reason="root ignores directory permissions, so nothing is unreadable",
)


@pytest.fixture()
def capsule(tmp_path: Path) -> Iterator[Path]:
    writer = CapsuleWriter(run_id="r-partial", base_dir=tmp_path / "runs")
    writer.open()
    yield writer.capsule_dir
    # Give every directory its permissions back so tmp_path can be removed: top
    # down, each child is opened up before os.walk descends into it.
    for root, dirs, _files in os.walk(writer.capsule_dir, topdown=True):
        for name in dirs:
            os.chmod(os.path.join(root, name), 0o700)


def _locked(capsule: Path, rel: str, mode: int, *, with_link: bool = True) -> Path:
    path = capsule / rel
    path.mkdir(parents=True)
    if with_link:
        (path / "planted").symlink_to("/etc/passwd")
    path.chmod(mode)
    return path


def test_a_clean_capsule_is_untampered(capsule: Path) -> None:
    report = inspect_capsule_after_workload(capsule)
    assert report.verdict == "untampered"
    assert report.not_swept == () and not report.partial


def test_an_unreadable_directory_makes_the_verdict_partial(capsule: Path) -> None:
    locked = _locked(capsule, "outputs/private", 0o000)
    report = inspect_capsule_after_workload(capsule)
    assert report.not_swept == ("outputs/private",)
    assert report.verdict == "partial"
    assert not report.tampered  # a warning, not a failure
    locked.chmod(0o700)
    assert (locked / "planted").is_symlink()  # it really was not swept


def test_a_listable_but_unsearchable_directory_never_raises(capsule: Path) -> None:
    _locked(capsule, "inputs/half", 0o400)
    report = inspect_capsule_after_workload(capsule)  # PermissionError before
    assert report.not_swept == ("inputs/half",)
    assert report.verdict == "partial"


def test_an_unreadable_outputs_directory_is_recorded_once(capsule: Path) -> None:
    (capsule / "outputs").chmod(0o000)
    report = inspect_capsule_after_workload(capsule)
    assert report.not_swept == ("outputs",)
    assert report.verdict == "partial"


def test_partial_and_tampered_are_both_recorded(capsule: Path) -> None:
    (capsule / "inputs" / "data.csv").symlink_to("/etc/passwd")
    _locked(capsule, "outputs/private", 0o000, with_link=False)
    report = inspect_capsule_after_workload(capsule)
    assert report.verdict == "tampered"
    assert report.partial and report.not_swept == ("outputs/private",)
    manifest: dict[str, object] = {}
    record_tamper_in_manifest(manifest, report)
    metadata = manifest["metadata"]
    assert isinstance(metadata, dict)
    assert "inputs/data.csv (symlink)" in metadata[TAMPER_METADATA_KEY]
    assert "outputs/private" in metadata[SWEEP_PARTIAL_METADATA_KEY]
    assert "outputs/private" in tamper_message(report)
    assert sweep_partial_message(report) is None  # tamper_message covers it


def test_a_partial_report_is_recorded_as_a_warning_only() -> None:
    report = TamperReport(not_swept=("outputs/private",))
    manifest: dict[str, object] = {"metadata": {"team": "a"}}
    record_tamper_in_manifest(manifest, report)
    assert manifest["metadata"] == {
        "team": "a",
        SWEEP_PARTIAL_METADATA_KEY: (
            "1 directory not swept (could not be opened or listed): outputs/private"
        ),
    }
    message = sweep_partial_message(report)
    assert message is not None and "outputs/private" in message
    assert "a warning, not a failure" in message


def test_an_untampered_report_writes_nothing() -> None:
    manifest: dict[str, object] = {"metadata": {"team": "a"}}
    record_tamper_in_manifest(manifest, TamperReport())
    assert manifest == {"metadata": {"team": "a"}}
    assert sweep_partial_message(TamperReport()) is None


def test_the_partial_summary_is_bounded() -> None:
    report = TamperReport(
        not_swept=tuple(f"d{i:03}" for i in range(30)), not_swept_omitted=5
    )
    summary = report.partial_summary()
    assert summary.startswith("35 directories not swept")
    assert "d019" in summary and "d020" not in summary
    assert summary.endswith("; and 15 more")


def test_a_tampered_only_report_is_unchanged() -> None:
    report = TamperReport(findings=(TamperFinding("model-calls.jsonl", "symlink", "removed"),))
    assert report.verdict == "tampered" and not report.partial
    assert "Also:" not in tamper_message(report)
