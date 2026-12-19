"""``nova experiment run`` writes its dataset facet before the capsule is sealed."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.eval.dataset_provenance import read_facets
from novafabric.eval.experiment import ExperimentTarget, TargetKind
from novafabric.eval.experiment_dataset import load_dataset
from novafabric.eval.experiment_runner import run_experiment

from .test_replay_capsule_verifies_when_sealed import (  # noqa: F401 -- fixtures
    _isolated,
    sealing,
)

runner = CliRunner()


@pytest.mark.usefixtures("sealing")
def test_the_dataset_facet_is_covered_by_the_seal(tmp_path: Path) -> None:
    dataset = tmp_path / "items.jsonl"
    dataset.write_text(json.dumps({"item_id": "a", "input": "x"}) + "\n")
    loaded = load_dataset(dataset)

    experiment = run_experiment(
        loaded,
        [sys.executable, "-c", "print('{input}')"],
        target=ExperimentTarget(kind=TargetKind.AGENT, ref="stub@1.0.0"),
        runs_dir=tmp_path / "runs",
    )

    capsule = Path(experiment.runs[0].capsule_ref)
    assert (capsule / ".seal").is_dir()
    (facet,) = read_facets(capsule)
    assert facet.dataset_hash == loaded.dataset_ref.dataset_hash
    checked = runner.invoke(app, ["verify", "--strict", str(capsule)], terminal_width=400)
    assert checked.exit_code == 0, checked.output
