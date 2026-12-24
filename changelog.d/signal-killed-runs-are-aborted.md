---
section: Changed
---

- **A workload killed by a signal is now recorded `status: aborted`, not `failure`.** This covers a
  local workload ended by a signal and a batch job its scheduler reports as killed; `error.type` is
  `KilledBySignal`. A run stopped at its deadline (any runner; `error.type: Timeout`, exit code
  124) is `aborted` too. For LSF, "reported as killed" means `bjobs` gives a `TERM_*` termination
  reason (experimental: tested against IBM's documentation, not a live LSF cluster). A filter on `status = failure` no longer returns these runs: include `aborted`.
  `nova diagnose verify`, the FAIR RO-Crate export and the dashboard's failed-runs strip and status
  filters treat `aborted` as a failed run.
