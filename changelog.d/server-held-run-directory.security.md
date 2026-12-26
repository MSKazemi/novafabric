---
section: Security
---

- **`nova server` keeps to the run directory it found.** A `/v0` route that reads, scores,
  exports, verifies, replays or deletes a run now refuses (`409 run_changed`) when that directory is
  replaced or made a link while the request runs, as `nova serve` does. `DELETE
  /v0/capsules/{run_id}` and bulk delete also refuse an entry that is a link, and delete only the
  directory that passed the delete checks.
