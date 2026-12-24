---
section: Fixed
---

- **`--runner pbs` can submit to OpenPBS again.** The job script named variables that were not set, which
  OpenPBS's `qsub` refuses ("cannot send environment with the job"). Only a `PYTHONPATH` that is set is forwarded.
- **A finished PBS job the server no longer knows is no longer recorded as a timeout.** OpenPBS keeps no finished
  job unless `job_history_enable` is set, so a successful run was waited for until the deadline and recorded as
  `aborted`, exit 124. The job script now records its exit status, and that is used. When none is found
  either, the run is `aborted`, exit 1, with `error.type: OutcomeUnknown` and a warning: it may have succeeded.
- **The LSF job report no longer puts secrets in the capsule.** LSF quotes the whole job script in the `-o` log,
  with the `extra_env` values and `--password`/`--token`/`--api-key` style arguments. They are now masked in the
  log and in the recorded stdout once the job ends, if the report is there within a few seconds and the log can
  be rewritten. Otherwise a warning names the log, which can still hold them, and the runner result's
  `runner_metadata` has `job_report_unmasked: true`. A capsule written by an earlier version with `--runner lsf`
  can hold them in `outputs/stdout.txt` and `stdout.<jobid>.log`; check before sharing it.
- **A Slurm, PBS or LSF job is no longer requeued into the same capsule.** After a preemption or a node failure the
  scheduler could start the workload again, and the calls of both attempts were recorded as one run. Jobs are
  submitted as not requeueable (`--no-requeue`, `-r n`, `-rn`), so a preempted run ends and is recorded as such.
  Tested with stub schedulers, not against a live PBS or LSF cluster.
