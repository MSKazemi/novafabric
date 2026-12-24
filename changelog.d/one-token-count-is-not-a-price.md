---
section: Fixed
---

- **A model call with only one of its two token counts is no longer priced as if it were
  complete** (works today). Such a call, for example one imported over OTLP without an output
  count, was priced on the count it had and shown as a full cost. It is now unpriced, and
  `nova cost estimate`, `nova cost report` and `/api/cost/report` count it as left out; the
  dashboard's run list marks a cost that leaves calls out with `≥`. A count that only the
  `gen_ai.usage.*` fields state is now priced with those of `nova.usage`. An embeddings call
  has no output tokens and is still priced. Rows already in ClickHouse or DuckDB keep what
  was stored.
