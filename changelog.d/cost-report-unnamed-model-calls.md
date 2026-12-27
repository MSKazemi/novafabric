---
section: Fixed
---

- **Cost reports count model calls that name no model.** An imported OTLP chat or embeddings span
  need not name one. `GET /api/cost/report` and the console left such calls out of calls, tokens
  and cost, and nothing was marked unpriced. They are now listed as `(unknown)`, as
  `nova cost estimate` lists them: unpriced unless the record has its own cost. The DuckDB and
  ClickHouse reports, `nova cost report` and the lineage insights cost hotspots use the same name, `nova capture --emit-spool` now
  sends these calls (with `model_id: null`), and `nova query` includes them when it says that a
  token sum is partial. Counts and token totals can be higher than before, and a cost total that
  includes an unpriced call of this kind is a lower bound.
