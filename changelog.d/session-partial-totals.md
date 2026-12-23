---
section: Fixed
---

- **`nova session show` marks partial totals.** A duration, token or cost total that only some
  members recorded now reads `at least N, from X of Y members`. `--json` adds
  `duration_reported_members`, `tokens_reported_members` and `cost_reported_members` to `stats`;
  existing keys and values are unchanged.
