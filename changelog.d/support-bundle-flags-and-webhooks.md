---
section: Security
---

- **The redaction ruleset (now `v9`) removes more credentials.** Values under `pwd` and `pepper`
  keys (including `NOVA_PII_PEPPER`), the value after a secret command-line flag such as
  `--token <x>` or `--password <x>`, and the secret path of a Slack or Discord webhook URL were
  written to support bundles unchanged. A shell's `PWD=` line is now redacted too. Bundles made
  before this change may hold such values.
