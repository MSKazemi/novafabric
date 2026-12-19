---
section: Changed
---

- **`nova serve` with no runs index reads at most 2,000 capsules per request, and says what it left
  out.** The run list and run search used to load every capsule; over the limit they now add a
  `truncation` block and the Runs tab says the list is partial. The run counts and the local cost
  total are refused (`truncated_source`) rather than shown smaller. Rebuild the runs index
  (Infra → Maintenance → reindex runs) to list and count every run.
