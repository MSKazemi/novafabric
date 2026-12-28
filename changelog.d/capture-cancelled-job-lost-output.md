---
section: Fixed
---

- **More ways of losing output are now marked incomplete.** A batch job cancelled before its log
  files reached the submit host, a `bsub`, `qsub`, `sbatch` or `kubectl apply` submit that timed out
  or was interrupted, and output the `docker` client had not read when the deadline ended it, now
  set `metadata.workload_output: incomplete`. An interrupted capture now prints the warning too.
