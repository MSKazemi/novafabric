---
section: Fixed
---

- **A recurring stats error no longer keeps new runs out of the run list.** `nova serve` refreshes its
  stats and its runs index in separate steps, so a failure of one does not skip the other. Each failure
  is logged when it starts and when it changes, as `stats refresh failed` or
  `runs index refresh failed`.
