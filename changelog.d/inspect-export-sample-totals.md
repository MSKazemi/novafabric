---
section: Fixed
---

- **`nova eval export-inspect` keeps the sample totals of an imported Inspect log.** It counted
  only scored samples, so a run where 3 of 4 samples errored was exported as 1 of 1 completed.
  The JSON export now states the imported log's `total_samples` and `completed_samples`.
