---
section: Fixed
---

- **A `slurm`, `lsf` or `pbs` job that cannot enter the submit directory now fails.** It could run the
  command in another directory and record success. The command is now not run, the job's stderr names
  the directory, and the capsule records the run as a workload that never started.
- **A `docker` workload that exits with 125 is no longer reported as never started.** `nova capture`
  reports a setup failure only when there is evidence that Docker failed: the daemon's events, the
  container ID file, or Docker's own error line.
- **Scheduler job logs must be regular files.** A FIFO at a log path could stop `nova capture` from
  finishing, and a symbolic link was followed into the capsule. Such a log is now not read, and the
  run is marked as having incomplete output. An `output_dir` that is itself a link still works.
