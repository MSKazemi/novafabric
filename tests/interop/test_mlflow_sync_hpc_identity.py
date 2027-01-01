"""What the tags of a delayed publish can tell about a SLURM job, and what they cannot.

No MLflow and no server: a publish without a destination only lists the tags.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from novafabric.interop.mlflow_sync import publish_run

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "mlflow_hpc"
_PER_CAPSULE = {
    "novafabric.sync.record_id",
    "novafabric.capsule.run_id",
    "novafabric.capsule.digest",
}


def _scheduler_tags(tmp_path: Path, name: str) -> dict[str, str]:
    """The tags of one fixture that say where in the job the run was."""
    capsule = tmp_path / name
    shutil.copytree(FIXTURES / name, capsule)
    receipt = publish_run(capsule, experiment_id="1")
    assert receipt.status == "local_only"
    assert _PER_CAPSULE <= set(receipt.tags)
    return {key: value for key, value in receipt.tags.items() if key not in _PER_CAPSULE}


@pytest.mark.parametrize(
    ("first", "second", "key", "values"),
    [
        ("array-task-1", "array-task-2", "novafabric.slurm.array_task_id", ("1", "2")),
        ("requeue-first", "requeue-second", "novafabric.slurm.restart_count", (None, "1")),
    ],
    ids=["array-tasks", "requeued-attempts"],
)
def test_array_tasks_and_requeued_attempts_are_told_apart(
    tmp_path: Path, first: str, second: str, key: str, values: tuple[str | None, str | None]
) -> None:
    found = (_scheduler_tags(tmp_path, first), _scheduler_tags(tmp_path, second))

    assert tuple(tags.get(key) for tags in found) == values


def test_two_ranks_of_a_captured_job_cannot_be_told_apart(tmp_path: Path) -> None:
    """The limit the guide states: nova capture records no rank."""
    first = _scheduler_tags(tmp_path, "rank-a")

    assert first == _scheduler_tags(tmp_path, "rank-b")
    assert first == {"novafabric.slurm.job_id": "6000"}
