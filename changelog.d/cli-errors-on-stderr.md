---
section: Fixed
---

- **CLI: several commands wrote their error message to stdout, also with `--json`.** The errors of
  `nova annotate`, `label`, `ledger`, `prompt`, `retention`, `safety-case`, `session` and
  `pii status` now go to stderr, so a script that reads JSON from stdout gets JSON or nothing. A
  script that looked for these messages on stdout must read stderr.
