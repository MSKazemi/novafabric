---
section: Fixed
---

- **A safety-case eval claim is no longer supported beside impossible counts.** An eval result
  with, say, 200 successes in a sample of 100 fell back to its stored confidence interval and
  could read SUPPORTED. Such counts now give no interval, so the claim is not supported.
