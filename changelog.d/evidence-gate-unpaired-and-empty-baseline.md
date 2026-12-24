---
section: Fixed
---

- **The evidence gate and golden baselines no longer pass over evidence that is not there.**
  These are behaviour changes:
  - `nova eval evidence-gate` (experimental) reports `UNKNOWN` (`item_unpaired`) when any item
    lacks the metric on one side or both. Such items were left out of the statistics, so a
    candidate that failed them could be a `PASS_CANDIDATE`.
  - `nova assure-baseline pin` (experimental) exits `2` for a directory without `capsule.yaml`,
    and `verify` reports such a directory as a mismatch. An empty directory could be pinned
    and verified.
