---
section: Fixed
---

- **The budget gate no longer certifies partly recorded tokens or energy.** Tokens are unmeasured
  unless every logical model call records both an input and an output count, and energy unless every
  receipt carries a figure; before, the rest was summed and reported as measured. With
  `missing_evidence: require_measured` such a run is now denied.
