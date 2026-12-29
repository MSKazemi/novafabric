---
section: Added
---
- **Console and reports say when calls were not captured** (experimental): for a run whose capture could not record model or tool calls, the run list and run summary read *calls not captured* (or *may be partial*) instead of a plain 0; `/api/runs`, `/api/runs/search` and `/api/runs/{run_id}` carry an optional `capture_gaps` object, and the run-history, executive-summary and cost-burn reports add a column where a run has such a gap.
