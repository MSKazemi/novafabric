---
section: Fixed
---

- **`nova cost usage-breakdown` says `unknown` when no usage was reported.** A manifest without
  `usage_totals` was shown as 0 tokens, no reasoning and not multimodal. The text now says
  `unknown`; with `--json` and in `POST /api/cost/usage-breakdown`, `counted_tokens`,
  `has_reasoning_tokens`, `is_multimodal` and `extra_total` are then `null`. A client that reads
  them as numbers or booleans must accept `null`. A reported 0 is still 0.
