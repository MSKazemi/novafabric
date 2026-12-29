---
section: Fixed
---
- **The remaining server handlers that parse a capsule manifest do it in a thread.** These are
  asset promote and rollback, redaction's check for an unfinished seal removal, run reindex and
  saving a view in `nova serve`, and asset promote and seal verify of an absent capsule in
  `nova server`. A run asked for by a manifest `run_id` that differs from its directory name is
  parsed off the event loop too. A test now fails when a handler reaches a manifest parser on
  the loop, and the longest stall with a manifest at the read limit is recorded in
  [benchmarks](docs/benchmarks.md).
