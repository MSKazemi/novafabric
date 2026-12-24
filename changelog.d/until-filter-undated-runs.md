---
section: Fixed
---

- **A run with no date is now left out by `until`, with or without the runs index.** Before, the run
  list, run search and date-bounded reports included it when there was no index and left it out when
  there was one. An empty `created_at` counts as no date in both.
