---
section: Fixed
---

- **Fixed:** `nova diff` reads `capture-health.json`. When capture lost a model or tool call, or
  the file cannot be read, and no difference is listed, the report says `complete: false` and
  `--assert-no-regressions` exits `2`. Before, two runs that each lost their only model call
  compared as identical and passed. Every output format and `GET /api/diff`
  (`records_not_captured`) say which side lost how many.
