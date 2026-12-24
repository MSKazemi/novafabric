---
section: Fixed
---

- **A search no longer fails on a command that holds a number.** With no runs index, one capsule
  with `command: [a, 3]` made `?q=` on `/api/runs` and `/api/runs/search`, and `?agent=` on the
  run-history report, answer 500. These lists now give each command word as text.
