---
section: Fixed
---

- **`nova suggest-register` counts a tool's calls across the capsules it scans.** The two-call
  minimum was applied to each capsule before adding up, so tools called once per run were missing
  and `Calls` was too low. The same applies to the suggestion endpoints of `nova serve` and
  `nova server`. A single capsule given by name is judged as before.
