# SLURM capsules for the delayed MLflow publish

Made-up manifests with only the fields `publish_run` reads.

| Folders | Case |
|---|---|
| `array-task-1`, `array-task-2` | two tasks of one job array |
| `requeue-first`, `requeue-second` | one job that SLURM requeued |
| `rank-a`, `rank-b` | two ranks of one job, as `nova capture` records them: without a rank |

The test says which of these the MLflow tags can tell apart.
