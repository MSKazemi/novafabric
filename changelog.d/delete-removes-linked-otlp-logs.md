---
section: Fixed
---

- **Deleting or purging a run now removes its linked OTLP log records.** `nova capsule delete`, the
  `nova retention apply` purge and the delete routes left `runs/<run_id>.jsonl` of the OTLP log store
  in place, with the body text when `NOVAFABRIC_OTLP_LOGS_STORE_BODY` is on, and reported nothing. A
  file that cannot be removed keeps the capsule; records that may remain are named `otlp-logs` in
  `not_erased`. A capsule whose manifest names another run than its directory keeps that run's
  records; capsule stores that share one log store can still lose records when a copied capsule
  that kept its name is deleted. Records filed by trace id or day, and records received after the delete, are left in
  place. Files of runs deleted with an earlier release stay: remove them from
  `$NOVAFABRIC_OTLP_LOG_DIR/runs` (default `$NOVAFABRIC_HOME/otlp-logs/runs`) by hand.
