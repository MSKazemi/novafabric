---
section: Fixed
---

- **The budget gate no longer counts a job's energy twice.** After `nova energy attest` on a SLURM
  capsule, the `sacct` job total and the per-action shares were both summed, doubling `energy_kwh`.
  The conservation sum had the same error.
- **A `declared` energy estimate is no longer reported as measured by the budget gate.** Energy is
  unmeasured for such a capsule, so an `energy_kwh` ceiling follows `missing_evidence`.
- **A RAPL counter missing from one energy sample no longer lowers the node total.** A counter
  missing from the first or last sample now gives `unavailable` receipts.
