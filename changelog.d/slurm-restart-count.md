---
section: Added
---

- **The capsules of a requeued Slurm job can be told apart (experimental).** Every attempt has the same job id.
  `host.slurm.restart_count` now records `SLURM_RESTART_COUNT`, and `publish_run` sends it as the MLflow tag
  `novafabric.slurm.restart_count`. Slurm reports no count for a first attempt; the field is then absent, not 0. The
  field is optional and old capsules stay valid, but an older `nova validate` rejects a capsule that has it.
- **The Slurm test bed has a requeue case:** `deploy/hpc/slurm-testbed/testbed.sh requeue`.
