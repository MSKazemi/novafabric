---
section: Added
---

- **The Slurm test bed can prove an offline job with a later MLflow publish (experimental).**
  `deploy/hpc/slurm-testbed/testbed.sh offline-mlflow` captures a job array on a compute node with no default route,
  verifies the capsules, then starts an MLflow server and publishes them with `publish_run`. It fails if the job
  contacted the tracking address, if publishing twice makes a third run, or if job output reaches MLflow.
