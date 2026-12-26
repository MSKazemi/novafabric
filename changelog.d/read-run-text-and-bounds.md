---
section: Security
---

- **The replay reads give a role below `admin` the run's verdict without the run's text in the
  verdict, reason and errors.** This now holds for `/v0/replays` (the job's `error` and the reports
  its events carry) and for the recorded replays of `GET /api/runs/{run_id}/replayability`
  (`divergence_reason` and `fidelity`), as the console read `jobs-status` already did. Such text reads
  `[REDACTED]`; `admin` gets it as before.
- **`GET /api/aibom/status` has a time limit and runs one check at a time.** A second request while
  one runs gets 429 with `Retry-After`; a check over 10 seconds gets 504, and `nova aibom status`
  prints the counts. A deeply nested `aibom.json` counts as invalid.
- **The error for an invalid comment record names the error type only, and its line in
  `comments.jsonl`.** It no longer quotes the record, from a capsule's log or from the registry, so
  comment text does not reach the server log.
