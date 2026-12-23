---
section: Fixed
---

- **A call with no reported usage is no longer a free call.** The capture hooks write `0`/`0`
  tokens when a provider sends no usage. Without a `nova.usage` block, such a call is now
  unpriced instead of an estimated $0.00, and it leaves the budget gate's `tokens` unmeasured.
- **The budget gate's `total_tokens` counts Anthropic cache reads and writes**, and a larger
  provider total (Gemini thinking tokens). A token ceiling that used to pass can now deny.
- **`nova cost estimate` and `nova session show` say when a total is partial.** New
  `unpriced_calls` (estimate `--format json`) and `cost_unpriced_calls` (session `--json`
  `stats`), and a `partial` note in the text output.
