"""A replay manifest that names a digest under a key that is not text is reported, not a crash."""

from __future__ import annotations

import datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.evidence.comparison_support import binding_problems, derive_binding

_FIDELITY = {"verdict": "faithful", "checks": [["exit_code", True, 0, 0]]}


def _capsule(root: Path, name: str, **manifest: Any) -> Path:
    capsule = root / name
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    return capsule


@pytest.mark.parametrize(
    "digests",
    [{1: {}}, {1: {}, "a": {}}, {datetime.date(2026, 1, 1): 1}],
    ids=["number", "number-and-text", "date"],
)
def test_the_changed_file_is_named(tmp_path: Path, digests: dict[Any, Any]) -> None:
    original = _capsule(tmp_path, "original", run_id="r1")
    replay = _capsule(
        tmp_path, "replay", run_id="r2", replay_of_run_id="r1", replay_mode="mocked",
        evidence_digests=digests,
    )

    binding, why = derive_binding(original, replay, _FIDELITY)
    problems = binding_problems(
        {"run_id": "r1", "fidelity": {"binding": {}}}, replay, original
    )

    assert binding is None and why is not None and "changed after they were recorded" in why
    assert any("changed after they were recorded" in problem for problem in problems)
