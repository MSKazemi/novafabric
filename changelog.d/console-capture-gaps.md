---
section: Added
---
- **Console and reports say when calls were not captured** (experimental): for a run whose capture could not record model or tool calls, the run list and run summary read *calls not captured* (or *may be partial*) instead of a plain 0; `/api/runs`, `/api/runs/search` (not its content scopes) and `/api/runs/{run_id}` carry an optional `capture_gaps` object, and the run-history, executive-summary and cost-burn reports add a column where a run has such a gap (the streamed run-history CSV always has it). Analytics, Cost and the Home cost card say how many runs could not record every call and mark totals as at least, and a run whose manifest could not be checked reads *not checked*.
