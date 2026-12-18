---
section: Added
---

- **`GET /api/diff` and `GET /api/runs/{run_id}` accept `limit` and `offset`.** Counts and verdicts stay
  those of the whole run or comparison. Without them the responses are unchanged (#270).
