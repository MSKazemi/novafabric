---
section: Fixed
---

- Dashboard Diff tab: a tool call whose arguments or status changed, with the same result, was shown as
  "unchanged" in the structural diff. It is now shown as changed. `nova diff` and `GET /api/diff`
  already reported it correctly.
