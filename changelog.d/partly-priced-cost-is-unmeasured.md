---
section: Fixed
---

- **The budget gate no longer certifies a partly priced run.** When any logical model call records
  no cost amount or currency, `budget_block_from_capsule` reports cost as unmeasured instead of the
  sum of the priced calls. With `missing_evidence: require_measured` such a run is now denied.
