"""The upgrade pre-check reader against golden capsules, and against hostile ones."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from novafabric import _capsule_incomplete
from novafabric.evidence.upgrade_precheck import (
    EXTENSION_KEY,
    MAX_OBSERVATIONS,
    plan_digest,
    read_upgrade_precheck,
)

GOLDEN = Path(__file__).parents[1] / "fixtures" / "upgrade-precheck"
EXPECTED: dict[str, dict[str, Any]] = json.loads((GOLDEN / "expected.json").read_text("utf-8"))
UNKNOWN = ("unknown", "unknown", "unknown", "unknown")


def test_every_golden_capsule_has_an_expected_report() -> None:
    stored = {f"{d.parent.name}/{d.name}" for d in GOLDEN.glob("*/*") if d.is_dir()}

    assert stored == set(EXPECTED)


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_a_golden_capsule_reads_as_expected(name: str) -> None:
    report = read_upgrade_precheck(GOLDEN / name)

    fields = report.model_dump(include={"seal", "advice", "decision", "outcome", "reasons"})
    assert fields == EXPECTED[name]
    if name.startswith("invalid/"):
        assert report.reasons


def _record(**sections: Any) -> dict[str, Any]:
    digest = plan_digest(b"synthetic plan")
    return {
        "advice": {
            "source": "tool",
            "plan_digest": digest,
            "assessed_at": "2026-01-01T10:00:00Z",
            "from_version": "5.0.1",
            "target_version": "5.0.2",
            "conditions": [],
        },
        "decision": {
            "verdict": "approved",
            "plan_digest": digest,
            "decided_by": "admin-a",
            "decided_at": "2026-01-01T11:00:00Z",
            "proof": {"source": "change-tickets", "reference": "CHG-1"},
        },
        "observations": [
            {
                "source": "clusterversion-export",
                "observed_at": "2026-01-01T12:00:00Z",
                "version": "5.0.2",
                "state": "Completed",
            }
        ],
        **sections,
    }


def _capsule(
    directory: Path, record: Any, *, name: str = "capsule.yaml", **manifest: Any
) -> Path:
    # JSON is YAML, so one writer serves both manifest names.
    body = {"run_id": "synthetic", **manifest, "extensions": {EXTENSION_KEY: record}}
    (directory / name).write_text(json.dumps(body), encoding="utf-8")
    return directory


def _refusal(capsule: Path) -> str:
    report = read_upgrade_precheck(capsule)
    assert (report.seal, report.advice, report.decision, report.outcome) == UNKNOWN
    (reason,) = report.reasons
    return reason


def test_the_record_used_below_is_accepted_as_it_is(tmp_path: Path) -> None:
    report = read_upgrade_precheck(_capsule(tmp_path, _record()))

    assert (report.decision, report.outcome, report.reasons) == ("approved", "succeeded", [])


def test_a_missing_capsule_is_named(tmp_path: Path) -> None:
    assert _refusal(tmp_path / "absent") == "no capsule directory"
    assert _refusal(tmp_path) == "no capsule manifest"


def test_a_linked_capsule_file_is_refused(tmp_path: Path) -> None:
    capsule = tmp_path / "run"
    capsule.mkdir()
    _capsule(tmp_path, _record())
    (capsule / "capsule.yaml").symlink_to(tmp_path / "capsule.yaml")

    assert _refusal(capsule) == "the capsule holds a symbolic link"


def test_a_special_file_is_refused_without_waiting_on_it(tmp_path: Path) -> None:
    os.mkfifo(tmp_path / "capsule.yaml")

    assert _refusal(tmp_path) == "the capsule manifest is not a regular file"


def test_an_oversized_manifest_is_refused(tmp_path: Path) -> None:
    _capsule(tmp_path, _record(), padding="x" * (16 * 1024 * 1024))

    assert _refusal(tmp_path) == "the capsule manifest is too large"


@pytest.mark.parametrize("name", ["capsule.yaml", "capsule.json"])
def test_an_incomplete_capture_is_refused_whatever_its_size_or_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.setattr(_capsule_incomplete, "_MAX_MANIFEST_BYTES", 10)
    _capsule(tmp_path, _record(), name=name, metadata={"capture_incomplete": "synthetic"})

    assert _refusal(tmp_path) == "the capsule is an incomplete capture"


@pytest.mark.parametrize(
    "source",
    ["tool\u200b", " tool", "\uff54\uff4f\uff4f\uff4c", "TOOL"],
    ids=["zero-width", "padded", "full-width", "upper-case"],
)
def test_a_proof_source_spelled_like_the_tool_is_not_independent(
    tmp_path: Path, source: str
) -> None:
    record = _record()
    record["decision"]["proof"]["source"] = source

    assert read_upgrade_precheck(_capsule(tmp_path, record)).decision == "unknown"


def test_a_version_change_made_of_spaces_is_not_one(tmp_path: Path) -> None:
    record = _record()
    record["advice"]["from_version"] = "5.0.2 "

    assert read_upgrade_precheck(_capsule(tmp_path, record)).outcome == "unknown"


def test_reasons_are_bounded_and_printable(tmp_path: Path) -> None:
    unknown = {f"section-{i}\x1b[2J\nseal: valid": 1 for i in range(5000)}
    bad = [{"state\x1b[2J": "x"}] * MAX_OBSERVATIONS

    report = read_upgrade_precheck(_capsule(tmp_path, _record(observations=bad, **unknown)))

    assert len(report.reasons) == 2
    assert all(reason.isprintable() and len(reason) < 500 for reason in report.reasons)
    assert "and 4995 more" in report.reasons[0]


def test_more_observations_than_are_read_do_not_settle_the_outcome(tmp_path: Path) -> None:
    record = _record()
    record["observations"] *= MAX_OBSERVATIONS + 1

    report = read_upgrade_precheck(_capsule(tmp_path, record))

    assert report.outcome == "unknown"
    assert report.reasons == [f"outcome: more than {MAX_OBSERVATIONS} observations"]
