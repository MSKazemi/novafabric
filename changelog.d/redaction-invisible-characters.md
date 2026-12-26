---
section: Fixed
---

- **Support bundles, exception texts, the audit log and SIEM exports mask secrets also when they hold
  invisible characters.** Zero-width, bidirectional and other format or control characters no longer
  keep a secret, a key name or a private-key block from the redaction rules (ruleset `v25`), or a home
  path, user name or host name from the support bundle's local identity scrub (`v2`). Files written
  before are not changed. Make a support bundle again before you share it.
