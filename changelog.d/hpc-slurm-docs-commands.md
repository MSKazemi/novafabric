---
section: Fixed
---

- **The Slurm guides give commands that work.** Two `nova capture --runner slurm` examples had no `partition`, which
  the runner refuses. The guides described `.novafabric/runners.yaml`, for Docker too, which no release reads: give
  each option with `--runner-option`. The advice to keep the seal log on a shared filesystem is corrected: it must be
  local to the node. The Slurm example now covers the installation, a job array and a requeued job.
- **The Slurm prolog and epilog name the right version.** The spool base was `/tmp/novafabric` up to v0.122.0;
  v0.123.0 was never published.
