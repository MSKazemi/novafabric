---
section: Fixed
---

- **A timed-out `bsub` or `qsub` is no longer recorded as a job that never started** (works today, checked
  with stub clients only). The run is `timeout` (exit 124), the runner tries to cancel the job, and says
  when it may still be running.
- **Ctrl-C (or a forwarded signal) during a submit now tries to cancel the job** for `slurm`, `lsf`, `pbs`
  and `kubernetes`. The capsule is finalised as `aborted` only when the job is confirmed stopped; otherwise
  a warning says it may still be running.
- **New default job names**, so such a job can be found: LSF `nf-<run-id>`, PBS `nf-<last 12 characters>`
  (both were `nova-<first 8 characters>`, which two runs started together could share).
- `nova capture --timeout` help no longer says the default is 600 s for every runner.
