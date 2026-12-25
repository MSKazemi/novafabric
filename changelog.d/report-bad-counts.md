---
section: Fixed
---

- **A call count that is not a number no longer breaks the reports.** One `capsule.yaml` with
  text, `.inf` or an oversized number under `model_call_count` or `tool_call_count` could make the
  cost-burn and executive-summary reports, and with the runs index also other answers that read
  these counts, fail or add up a wrong total. Such a count is now added to no total and reads as
  `null`, and the reports say in `runs_missing_counts` how many runs have a count left out of
  their totals. That includes a run whose `capsule.yaml` is over the index limit. See
  [the API reference](docs/api-reference.md).
