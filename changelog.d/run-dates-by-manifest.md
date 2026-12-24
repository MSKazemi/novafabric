---
section: Fixed
---

- **The dashboard's cost report no longer misses a restored run, and an old run with a broken manifest
  is named (works today).** Without a runs index, the report on a large store went by the date of
  `model-calls.jsonl`, which a copy or a restore can change; now the manifest has to say that the run
  ended before the window. In a query or filter with a time window, a run whose `capsule.yaml` is not
  valid is in `unusable_capsules`, also when its `created_at` is before the window. One manifest with an
  impossible date no longer makes the run lists fail.
- **A restart of a shared `nova serve` no longer reads every manifest again for the first query with a
  time window (works today).** The dates of the runs are kept in `query-index.db`, about 150 bytes per
  run; deleting a run removes them. The very first such query takes longer than before, because each
  manifest is now checked in full.
