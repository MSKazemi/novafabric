"""A file the seal does not cover cannot support a claim."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from _seal_capsule import seal_in_place

from novafabric.safetycase.compiler import SafetyCaseCompiler
from novafabric.safetycase.models import BackingState

RUN = "01J00000000000000000000000"
TEMPLATE = "clymer-generic-v0"


def _write_evidence(cap: Path) -> None:
    (cap / "eval-results").mkdir()
    (cap / "eval-results" / "a.json").write_text(
        json.dumps({"successes": 100, "sample_size": 100, "consensus_verdict": "pass"})
    )
    (cap / "completeness.json").write_text(
        json.dumps(
            {"run_id": RUN, "event_counts": {"model": 3}, "generated_at": "2026-01-01T00:00:00Z"}
        )
    )


def _states(cap: Path) -> dict[str, BackingState]:
    case = SafetyCaseCompiler().build(cap, TEMPLATE)
    return {n.id: n.backing_state for n in case.nodes if hasattr(n, "backing_state")}


@pytest.mark.parametrize(
    ("before_sealing", "expected"),
    [(True, BackingState.SUPPORTED), (False, BackingState.CONTESTED)],
)
def test_only_evidence_the_seal_covers_supports_a_claim(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    before_sealing: bool,
    expected: BackingState,
) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    cap = tmp_path / RUN
    cap.mkdir()
    (cap / "capsule.yaml").write_text(f"run_id: {RUN}\n")
    if before_sealing:
        _write_evidence(cap)
    seal_in_place(cap, tmp_path / "work")
    if not before_sealing:
        _write_evidence(cap)

    states = _states(cap)

    assert states["C-harm-avoidance"] is expected
    assert states["C-logging"] is expected
