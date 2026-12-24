---
section: Fixed
---

- **A timed-out `sbatch` or `kubectl apply` is no longer recorded as a job that never started.** The run is
  `timeout` (exit 124), the runner tries to cancel the job, and says when it may still be running. Slurm jobs
  are now named `nf-<run-id>` (unless `SBATCH_JOB_NAME` is set) so that one can be found without its id.
- **Without `--timeout`, a longer `time` / `walltime` is no longer cancelled after 3600 s.** `--runner slurm`,
  `lsf` and `pbs` wait 3600 s (for the queue) plus the time limit you asked for.
