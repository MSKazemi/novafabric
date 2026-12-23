---
section: Fixed
---

- **The PBS job script kept in the capsule no longer holds secret argument values.** The values of
  `--password`/`--token`/`--api-key` style arguments are masked once `qsub` has read the script. A capsule
  written by an earlier version with `--runner pbs` can hold them in `nova-<run>.pbs`; check before sharing it.
- **An `output_dir` that cannot be created is a setup failure** for `--runner slurm`, `pbs` and `lsf`;
  it used to end `nova capture` with a traceback and an unfinalised capsule.
- **A Kubernetes run that timed out and could not delete its Job now says so** (`cancelled: false`,
  `cancel_error`, and a note that the Job may still be running).
