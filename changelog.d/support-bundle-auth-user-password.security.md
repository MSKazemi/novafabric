---
section: Security
---

- **A user and password written after `auth:` are masked** (ruleset `v27`, experimental). In support bundles,
  `nova serve` log lines and SIEM exports, the password in a line such as `auth: <user>:<password>`
  is replaced. Text such as `auth: ok` stays readable. The rule reads patterns and does not cover every
  form (see the masking limits under `nova support-bundle` in the CLI reference), so review files before
  you share them, also the ones made earlier.
