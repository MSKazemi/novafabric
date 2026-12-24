---
section: Fixed
---

- **`nova cost report` (ClickHouse) says when a run may be missing from its sums** (works today).
  A run whose `model-calls.jsonl` cannot be read is marked in a new `nova.cost_unread_runs` table
  by the `nova serve` ingest; the CLI warns on stderr with the number of runs, and
  `GET /api/cost/report` adds `unreadable_runs` and marks the total a lower bound, or states no
  cost when nothing else is priced. A later successful read withdraws the mark.
