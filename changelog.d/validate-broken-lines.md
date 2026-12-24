---
section: Fixed
---

- **A run with record lines that are not valid JSON is no longer called complete** (works today).
  `nova validate` still exits 0 for such a line in a stream whose readers skip it, as documented,
  but the warning now gives the file, the line numbers (at most ten) and says that the record of
  the run is not complete; the `Valid capsule` line says so too. `nova evidence completeness`
  counted such a line as an event: it is now left out of `event_counts` and counted in the new
  optional field `unreadable_counts`. A safety case that rests on such a run is contested, the
  EU AI Act Article 12, Annex IV, NIS2, GDPR Article 30 and NIST AI RMF reports say `partial`, and
  the dashboard's *Capture completeness* check no longer reads *Passed*
  (`POST /api/runs/{run_id}/verify` answers the new field `unreadable_lines`).
