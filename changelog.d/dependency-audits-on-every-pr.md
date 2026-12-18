---
section: Changed
---

- **The dependency audits report on every pull request to `main` and run daily.** `pip-audit` and
  `npm audit` audit a pull request when it changes a dependency manifest or lockfile, or the audit
  itself; otherwise the job succeeds without auditing and says why. `npm audit` gains one
  aggregate check, `npm-audit-ok`. Pushes, scheduled runs and manual runs always audit. Neither
  check is required to merge yet ([RFC-0002](docs/rfcs/RFC-0002-required-checks-and-review.md)).
