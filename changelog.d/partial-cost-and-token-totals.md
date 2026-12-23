---
section: Fixed
---

- **A call with no reported usage is no longer a free call.** The capture hooks write `0`/`0`
  tokens when a provider sends no usage. Without a `nova.usage` block, such a call is now
  unpriced instead of an estimated $0.00, and it leaves the budget gate's `tokens` unmeasured.
- **The budget gate's `total_tokens` counts Anthropic cache reads and writes**, and a larger
  provider total (Gemini thinking tokens).
  **Upgrade note:** the token gate is stricter. A ceiling that used to pass can now deny:
  cache tokens now count, and with `require_measured` a call with no or partial usage denies
  (without it, tokens are skipped as unmeasured and the gate says so).
- **A cut stream is not a complete call.** A stream capture marked cut, or `input_tokens` with
  no output count, is unpriced and leaves the gate's `tokens` unmeasured.
- **The DuckDB cost report counts a `0`/`0` event as unpriced**, not as a priced $0.00.
  Events already stored keep their earlier marking.
- **`nova query` no longer adds different currencies.** A `cost` aggregate over calls in more
  than one currency is empty, with a warning; `--json` adds `mixed_currency_aggregates`.
- **`nova cost estimate` and `nova session show` say when a total is partial.** New
  `unpriced_calls` (estimate `--format json`) and `cost_unpriced_calls` (session `--json`
  `stats`), and a `partial` note in the text output.
- **Token sums say when calls are missing from them.** New `calls_without_tokens` in
  `/api/cost/report` (and `tokens_are_lower_bound` in its totals), `/api/runs/cost-summary` results and
  `nova cost report` rows, and `calls_without_usage` in `nova lineage insights` hotspots.
- **`nova cost report` marks unpriced calls**: `unpriced_calls` per JSON row and a warning on
  stderr. The table and CSV columns are unchanged. The ClickHouse table gains a
  `tokens_reported` column, added when `nova serve` starts; rows stored earlier read as reported.
