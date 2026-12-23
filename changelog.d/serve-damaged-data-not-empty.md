---
section: Fixed
---

- **`nova serve` no longer answers some damaged data as empty.** A damaged line in
  `energy-receipts.jsonl` was skipped, so `/api/runs/{id}/energy` could report no receipts, and
  `/api/runs/suggest-register` returned an empty list when a capsule could not be analysed: both
  now answer 422. A damaged or non-SQLite database file now answers 503 with the reason instead
  of a bare 500.
