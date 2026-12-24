---
section: Added
---

- **The Slurm test bed has a case for several ranks (experimental).** `deploy/hpc/slurm-testbed/testbed.sh ranks`, also
  part of `make test-live-slurm`, captures four ranks under `srun`, requeues them, stops one capture with SIGTERM and
  one with SIGKILL, measures what capture costs, checks the capsules offline and publishes them to MLflow afterwards.
