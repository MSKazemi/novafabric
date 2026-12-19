---
section: Fixed
---

- **The run reports and the analytics summary now say when a capsule's seal does not verify.**
  Run history and capsule compare flag the run. The executive summary and
  `/api/analytics/summary` state with `seal_invalid_count` how many runs in their totals have
  such a seal (the totals are unchanged), and with `seal_unchecked_count` how many sealed runs
  were left unchecked beyond the newest 1,000. The dashboard shows both counts. The run tree
  also takes a sealed run's status from the signed manifest, no longer from `capsule.json`.
