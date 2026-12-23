---
section: Changed
---

- **A workload killed by a signal is now recorded `status: aborted`, not `failure`.** This covers a
  local workload ended by a signal and a batch job its scheduler reports as killed; `error.type` is
  `KilledBySignal`. A filter on `status = failure` no longer returns these runs: include `aborted`.
  `nova diagnose verify`, the FAIR RO-Crate export and the dashboard's failed-runs strip and status
  filters treat `aborted` as a failed run.
