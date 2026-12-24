"""A record is not signed for a replay capsule whose seal may have been removed.

While ``novaseal.yaml`` cannot be used, a capsule without a seal cannot be told from one
whose seal was removed, so the binding of a comparison to it is a problem.
"""

from __future__ import annotations

from pathlib import Path

import yaml

from novafabric.evidence.comparison_support import binding_problems

from .test_unusable_seal_config import Host, _misspell, _never_sealed, host  # noqa: F401


def _seal_problems(capsule: Path) -> list[str]:
    run_id = yaml.safe_load((capsule / "capsule.yaml").read_text())["run_id"]
    predicate = {"run_id": run_id, "fidelity": {"binding": {}}}
    return [p for p in binding_problems(predicate, capsule) if "seal does not verify" in p]


def test_a_removed_seal_is_a_problem_while_the_config_cannot_be_used(
    host: Host,  # noqa: F811
) -> None:
    never = _never_sealed(host)
    assert _seal_problems(never) == []
    assert _seal_problems(host.signed) == []
    assert len(_seal_problems(host.stripped)) == 1  # a usable config finds it in the log

    _misspell(host)

    for capsule in (host.stripped, never):
        (problem,) = _seal_problems(capsule)
        assert "seal_config_unusable" in problem
