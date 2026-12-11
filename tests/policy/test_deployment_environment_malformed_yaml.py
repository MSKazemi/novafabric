"""``deployment_environment_from_capsule`` never raises on a malformed ``capsule.yaml``.

PyYAML raises more than ``YAMLError``: an impossible date is a ``ValueError`` from
its timestamp constructor, and deep nesting exhausts its recursive composer. Both
escaped the reader, whose contract is "``None``, never raises", and so crashed
``nova diff``, ``nova replay --environment`` and the evidence-export gate with a
traceback instead of reading the environment as unrecorded.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from novafabric.policy import deployment_environment_from_capsule
from novafabric.replay.environment_gate import (
    ReplayEnvironmentMismatchError,
    check_replay_environment,
)


def _capsule(tmp_path: Path, text: str) -> Path:
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text(text, encoding="utf-8")
    return capsule


@pytest.mark.parametrize(
    "text",
    [
        # Impossible calendar dates: PyYAML's implicit timestamp resolver matches
        # them and datetime() raises ValueError.
        "deployment_environment: production\ncreated: 2026-02-30\n",
        "created: 2026-13-01\ndeployment_environment: production\n",
        "deployment_environment: production\nstarted_at: 2026-12-11T25:61:00Z\n",
    ],
)
def test_an_impossible_date_reads_as_unrecorded(tmp_path: Path, text: str) -> None:
    assert deployment_environment_from_capsule(_capsule(tmp_path, text)) is None


def test_deep_nesting_reads_as_unrecorded(tmp_path: Path) -> None:
    depth = 10_000  # well past the default recursion limit of 1000
    text = "deployment_environment: production\nx: " + "[" * depth + "]" * depth + "\n"
    assert deployment_environment_from_capsule(_capsule(tmp_path, text)) is None


def test_a_valid_date_beside_the_field_still_reads(tmp_path: Path) -> None:
    text = "deployment_environment: production\ncreated: 2026-02-28\n"
    assert deployment_environment_from_capsule(_capsule(tmp_path, text)) == "production"


def test_the_replay_gate_refuses_instead_of_crashing(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, "deployment_environment: production\ncreated: 2026-02-30\n")
    with pytest.raises(ReplayEnvironmentMismatchError) as excinfo:
        check_replay_environment(capsule, "production")
    assert excinfo.value.recorded is None
