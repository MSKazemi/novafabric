---
section: Added
---

- **`npm run test:audit` collects the evidence for a dashboard review in one run** (experimental,
  for contributors, not in CI): pictures of every view at 1440, 1024, 768 and 390 px in both themes,
  axe findings, a comparison of the dashboard with the API and the CLI, and the speed numbers, from
  a real `nova serve` on made-up data. `test-results/audit/index.md` lists the commit, the date, what
  could not be recorded and what is not covered.
