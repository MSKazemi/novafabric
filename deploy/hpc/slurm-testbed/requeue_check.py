"""Submit-node half of ``requeue.sh``: compare the two capsules with the two attempts.

``requeue_check.py DIR JOB_ID`` prints one PASS line for each step and exits 1 at the first
failure. A test fixture for the Slurm test bed, not a tool.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import yaml

from novafabric.interop.mlflow_sync import publish_run


def expect(actual: object, wanted: object, what: str) -> None:
    if actual != wanted:
        print(f"FAIL: {what}: expected {wanted!r}, got {actual!r}", flush=True)
        raise SystemExit(1)


def main(base: Path, job_id: str) -> None:
    seen = [(base / "attempts" / n).read_text().split() for n in ("1", "2")]
    expect(seen, [[job_id, "unset"], [job_id, "1"]], "job id and restart count in each attempt")
    print("PASS: Slurm gave both attempts one job id, and a restart count to the second only")

    capsules = {}
    for capsule in (p for p in (base / "runs").iterdir() if p.is_dir()):
        capsules[(capsule / "outputs" / "stdout.txt").read_text().strip()] = capsule
    expect(sorted(capsules), ["attempt 1", "attempt 2"], "one capsule for each attempt")
    blocks, tags = [], []
    for _, capsule in sorted(capsules.items()):
        blocks.append(yaml.safe_load((capsule / "capsule.yaml").read_text())["host"]["slurm"])
        # With no destination this only lists the tags; nothing is contacted.
        sent = publish_run(capsule, experiment_id="1").tags
        tags.append({k: v for k, v in sent.items() if k.startswith("novafabric.slurm.")})
        nova = [sys.executable, "-c", "from novafabric.cli.main import app; app()"]
        checked = subprocess.run(
            [*nova, "validate", str(capsule)], capture_output=True, timeout=120, check=False
        )
        expect(checked.returncode, 0, f"nova validate {capsule.name}")
    expect([b["job_id"] for b in blocks], [job_id, job_id], "job id in the capsules")
    expect("restart_count" in blocks[0], False, "a restart count in the first capsule")
    expect(blocks[1].get("restart_count"), 1, "restart count in the second capsule")
    print("PASS: both capsules are valid; only the second records a restart, and it records 1")

    key = "novafabric.slurm.restart_count"
    expect([t.get(key) for t in tags], [None, "1"], "restart count among the MLflow tags")
    expect([t["novafabric.slurm.job_id"] for t in tags], [job_id, job_id], "job id among the tags")
    print("PASS: the tags for MLflow tell the two attempts apart")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("usage: requeue_check.py DIR JOB_ID")
    main(Path(sys.argv[1]), sys.argv[2])
