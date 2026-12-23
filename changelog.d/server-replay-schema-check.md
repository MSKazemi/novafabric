---
section: Fixed
---

- **A replay run by `nova serve` or `nova server` no longer evaluates tool schemas that contain
  regular expressions (`pattern`, `patternProperties`) in the server process.** The result then says
  `schema_drift_check: not_checked`, and `exact` mode there reports the capsule as not eligible.
  Other schemas are checked as before, and `nova replay` checks all of them.
