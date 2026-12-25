---
section: Security
---

- **A date over 64 characters is refused before it is parsed** (works today), and the refusal no
  longer repeats it. This covers `since` and `until` of a query (`nova query`, `nova serve` query
  and filter routes, dashboard widgets) and `severity`, `occurred_at` and `aware_at` when an
  incident is opened from `nova serve`.
