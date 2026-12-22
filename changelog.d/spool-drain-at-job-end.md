---
section: Added
---

- **The Slurm epilog drains the job's event spool before it stops the leaf.** `novafabric-spool-forwarder` gains an experimental job-end mode, `--drain-until-empty`, bounded by `--max-passes` and `--drain-timeout`. It exits `0` when the spool is empty and `3` when a limit stopped it with events left. The spool is never deleted, and a failed or unreachable hub leaves the events in it. The epilog's limits are `NOVAFABRIC_EPILOG_DRAIN_PASSES` and `NOVAFABRIC_EPILOG_DRAIN_TIMEOUT`; the epilog still exits `0`. **Upgrade step:** the epilog can now take up to 105 s with the defaults; keep that below Slurm's `EpilogTimeout`.
