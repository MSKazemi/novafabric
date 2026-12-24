---
section: Fixed
---

- **`--runner kubernetes` no longer drops `resources` given on the command line.** `--runner-option` always passes
  text, so the pod started without the limits and nothing said so. A JSON object is now accepted, and a value that
  cannot be read is refused before the Job is submitted.
- **A Kubernetes Job that was deleted no longer waits for the deadline.** The run is recorded as `killed`, exit 1,
  once two polls in a row report that the Job does not exist. It was recorded as a timeout.
- **An LSF job whose state cannot be read for an hour is no longer waited for**, as already for Slurm. LSF forgets
  finished jobs, so a run with `walltime=72:00` could wait for three days. The run is recorded as `timeout`, exit
  124, with `final_state: UNKNOWN`, and the runner tries to cancel the job.
- **A PBS job killed at a resource limit says which one.** OpenPBS exit statuses `-24` to `-29` were reported as
  "PBS could not run the job".
- **`--runner lsf` and `--runner pbs` no longer put the job's working directory on `sys.path`** when `PYTHONPATH` is
  unset. A file there could replace a module the workload imports. A script that relied on it needs
  `extra_env=PYTHONPATH=<dir>`.
- **The job-end spool drain no longer reports a spool as drained while it holds an unsent event (experimental).**
  When a job was killed just before it committed an event, `novafabric-spool-forwarder --drain-until-empty` exited
  `0`. It now exits `3`; a drain started 5 minutes after the event was written sends it.
- **A mistyped `NOVAFABRIC_EPILOG_DRAIN_TIMEOUT` no longer makes Slurm drain the node (experimental).** A value such
  as `40s` ended `epilog.sh` with a non-zero status before the drain ran. The default is now used, and
  `epilog.log` says so.
