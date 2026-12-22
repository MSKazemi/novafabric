---
section: Fixed
---

- **The failed-runs rows on the Runs tab are large enough to hit.** Each row's button was
  19 px tall, below the 24 px minimum pointer target of WCAG 2.2 success criterion 2.5.8; it
  is now at least 24 px. A new browser check turns on axe's `target-size` rule (off by
  default) for the Runs view at 768 and 1024 px. It covers that one criterion on that view
  only and is not a conformance claim.
