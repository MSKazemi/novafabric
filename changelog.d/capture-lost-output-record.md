---
section: Fixed
---

- **A capture that lost output now says so.** With the `local` and `docker` runners, output over the
  64 MiB cap, output a detached child still held open, or output that could not be read left a capsule
  that looked complete; so did an interrupted `docker` or `kubernetes` capture, which stores no output,
  and a `slurm`, `lsf` or `pbs` log over the cap. `capsule.yaml` now says
  `metadata.workload_output: incomplete`, `metadata.incomplete_streams` names the streams, and
  `nova capture` prints a warning, except after an interrupt. The stored output, the workload's exit status and what the secret
  scan sees are unchanged. `nova replay` no longer compares a stream named there, a
  `BIT_EXACT` comparison refuses it, and `nova experiment run` records an item it would have scored on
  incomplete stdout as `error`.
