"""Exact replay is not eligible when the capsule says calls may be missing.

A run that could not record its calls has no unseeded call to report, so without this an empty
call stream read as "every call has a seed".
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.replay import ReplayEngine, ReplayFlags
from novafabric.replay._engine import exact_findings

LOCK = {"mode": "deterministic"}


def _manifest(**metadata: str) -> dict[str, Any]:
    return {
        "run_id": "r",
        "capture_mode": "cli-wrapper",
        "command": ["true"],
        "metadata": metadata,
    }


@pytest.mark.parametrize(
    "metadata",
    [{"wire_capture": "not-reported"}, {"wire_capture": "unavailable"},
     {"wire_capture": "a-later-word"}, {"in_pod_capsule_sync": "failed"}],
    ids=["not-python", "unavailable", "unknown-word", "pod-capsule-lost"],
)
def test_a_run_with_uncaptured_calls_is_not_eligible(
    tmp_path: Path, metadata: dict[str, str]
) -> None:
    capsule = tmp_path / "cap"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text(yaml.dump(_manifest(**metadata)))
    (capsule / "env.lock").write_text(yaml.dump(LOCK))

    result = ReplayEngine(
        capsule_dir=capsule, flags=ReplayFlags(mode="exact"), base_dir=tmp_path / "replays"
    ).run()

    assert result.exact_eligible is False
    (reason,) = result.exact_reasons or []
    assert "calls may be missing" in reason


@pytest.mark.parametrize(
    "metadata",
    [{}, {"wire_capture": "installed"}, {"workload_output": "incomplete"}],
    ids=["no-field", "installed", "output-only"],
)
def test_whole_call_records_add_no_finding(metadata: dict[str, str]) -> None:
    assert exact_findings(LOCK, [], None, _manifest(**metadata)) == []
