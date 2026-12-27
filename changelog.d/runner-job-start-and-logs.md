---
section: Fixed
---

- **A `slurm` or `pbs` job that cannot enter the submit directory now fails.** It could run the
  command in another directory and record success. A job on a node that lacks the directory is now
  refused, also when its command uses only absolute paths: the command is not run, the job's stderr
  names the directory, and the capsule records a workload that never started. Make the directory you
  run `nova capture` in available on the compute nodes. `lsf` jobs are unchanged.
- **A `docker` workload that exits with 125 is no longer reported as never started.** `nova capture`
  reports a setup failure only when the daemon shows no start of the container and stderr has the
  Docker or Podman client's own error line.
- **Scheduler job logs must be regular files.** A FIFO at a log path could stop `nova capture` from
  finishing, and a symbolic link was followed into the capsule. Such a log is now not read, and the
  run is marked as having incomplete output. An `output_dir` that is itself a link still works.
