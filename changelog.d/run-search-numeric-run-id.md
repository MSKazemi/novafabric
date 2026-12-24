---
section: Fixed
---

- **A search no longer fails on a `run_id` written as a number.** With no runs index, one capsule
  with `run_id: 7` made `/api/runs?q=` and `/api/runs/search?q=` answer 500. The lists now give
  `run_id` as text, as the index does.
