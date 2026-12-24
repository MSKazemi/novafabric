---
section: Fixed
---

- **A promotion policy whose bypass limit is not a usable number no longer crashes verification.**
  With `bypass_valid_duration_hours` set to `NaN`, `Infinity` or a value too large for a duration,
  `nova seal verify` ended in a traceback once a bypass was stored. Such a policy now honours no
  bypass and the five checks run. Creating a bypass treats that limit as unreadable.
