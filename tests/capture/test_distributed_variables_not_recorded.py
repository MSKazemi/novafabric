"""``nova capture`` does not record the distributed-run variables, and the docs say so.

This pins today's behaviour, not a wish. If a change makes ``nova capture`` record them,
the first test fails: change it together with the pages that the last test reads.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.capsule.writer import CapsuleWriter as DistributedWriter
from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.interop.mlflow_sync import publish_run

DOCS = Path(__file__).resolve().parents[2] / "docs"
GROUP = "01HZY0000000000000000000GG"
PARENT = "01HZY0000000000000000000PP"
VARIABLES = {
    "NOVAFABRIC_GLOBAL_RUN_ID": GROUP,
    "NOVAFABRIC_PARENT_RUN_ID": PARENT,
    "NOVAFABRIC_RANK": "3",
    "NOVAFABRIC_WORLD_SIZE": "4",
    "NOVAFABRIC_DISTRIBUTION_ROLE": "worker",
}
FIELDS = {"global_run_id", "parent_run_id", "rank", "world_size", "distribution_role"}
#: The tags that ``publish_run`` makes from those fields.
TAGS = {f"novafabric.capsule.{name}" for name in ("global_run_id", "parent_run_id", "rank")}


@pytest.fixture(autouse=True)
def _one_rank_of_four(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name, value in VARIABLES.items():
        monkeypatch.setenv(name, value)
    for name, value in (("JOB_ID", "77"), ("NTASKS", "4"), ("PROCID", "3")):
        monkeypatch.setenv(f"SLURM_{name}", value)
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(tmp_path / "distributed"))


def _preview(capsule: Path) -> dict[str, str]:
    return publish_run(capsule, experiment_id="1").tags


def test_nova_capture_records_no_rank_and_no_group(tmp_path: Path) -> None:
    spool = tmp_path / "spool"
    result = CaptureOrchestrator(
        base_dir=tmp_path / "runs", emit_spool=True, spool_dir=spool
    ).run(command=[sys.executable, "-c", "pass"])
    capsule = tmp_path / "runs" / result.run_id

    manifest: dict[str, Any] = yaml.safe_load((capsule / "capsule.yaml").read_text())
    assert manifest["host"]["slurm"]["job_id"] == "77"  # the job is recorded
    assert {name for name in FIELDS if manifest.get(name) is not None} == set()
    for path in (p for p in capsule.rglob("*") if p.is_file()):
        text = path.read_text(encoding="utf-8", errors="replace")
        assert GROUP not in text and PARENT not in text, path.name
        assert not re.search(r"\b(world_size|distribution_role)\b", text), path.name

    tags = _preview(capsule)
    assert tags["novafabric.slurm.job_id"] == "77"
    assert TAGS.isdisjoint(tags)

    # The two ids are used in one other place, which the CLI reference names.
    events = [
        json.loads(line)
        for segment in sorted(spool.glob("*.jsonl"))
        for line in segment.read_bytes()[16:].splitlines()  # after the segment's header
        if line.strip()
    ]
    assert [(e["event_type"], e["global_run_id"], e.get("parent_run_id")) for e in events] == [
        ("RunStarted", GROUP, PARENT), ("RunCompleted", GROUP, None),
    ]


def test_the_distributed_writer_records_them() -> None:
    writer = DistributedWriter.from_env()
    writer.start()
    capsule = writer.commit()
    manifest = json.loads((capsule / "capsule.json").read_text())
    assert {name: manifest[name] for name in FIELDS} == {
        "global_run_id": GROUP, "parent_run_id": PARENT, "rank": 3, "world_size": 4,
        "distribution_role": "WORKER",
    }
    tags = _preview(capsule)
    assert {name: tags[name] for name in TAGS} == {
        "novafabric.capsule.global_run_id": GROUP,
        "novafabric.capsule.parent_run_id": PARENT,
        "novafabric.capsule.rank": "3",
    }


def test_the_docs_say_so() -> None:
    reference = (DOCS / "cli-reference.md").read_text(encoding="utf-8")
    for name in VARIABLES:
        (row,) = (line for line in reference.splitlines() if line.startswith(f"| `{name}` |"))
        assert "**`nova capture` does not record it**" in row, name
    guide = (DOCS / "integrations" / "mlflow.md").read_text(encoding="utf-8")
    for tag in TAGS:
        (row,) = (line for line in guide.splitlines() if line.startswith("|") and f"`{tag}`" in line)
        assert "`nova capture` does not record" in row, tag
