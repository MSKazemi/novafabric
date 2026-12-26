---
section: Security
---

- **`nova support-bundle` (experimental) shows less of your setup.** `config.redacted.yaml` now holds
  only listed server settings: switches, numbers, paths and the host of each URL. `host` and the two
  SAML attribute names are shown as written; other names and free values show as `[SET]` or as a
  count, and keys the server does not read are only counted. This computer's host name is replaced in
  any letter case.
  Redaction (ruleset `v26`, also used by the audit export and server error texts) covers `salt`,
  `…_pass`, `basic_auth`, Microsoft Teams webhook URLs and URLs written with escaped slashes (`\/`). The same names are masked after a command-line flag
  (`--db-pass x`). `doctor.json` no longer repeats
  environment values, or parts of a database password, in an error, and the archive is readable by its owner only. Review or delete
  bundles made with an earlier version before you share them.
