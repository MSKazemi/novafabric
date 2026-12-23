---
section: Fixed
---

- **The EU AI Act Art. 12 `period_of_use` row needs readable timestamps.** Any non-empty
  `created_at` and `finished_at`, such as `unknown`, marked the row `complete`. Both must now
  be ISO 8601 timestamps.
