---
section: Fixed
---

- **OTLP export keeps span times to the microsecond.** A rounding error moved about half of all
  times a fraction of a microsecond early, so a re-import recorded them 1 us short.
- **OpenLineage no longer reports a partial run as `COMPLETE`.** A run with `status` `failure`,
  `partial` or `aborted` is exported as `FAIL`, also when its exit code is 0 (partial adapter runs).
- **Imported runs are exported to OpenLineage.** A capsule with no command (OTLP and Temporal
  imports) produced no events; its job is now named after its `capture_mode`, e.g. `otel.import`.
