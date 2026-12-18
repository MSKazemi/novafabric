---
section: Changed
---

- **Release manifest format versions 1 and 2 are now documented as stable.** A field is added or
  changes meaning only with a new `format_version`, `verify` reads every earlier version, and an
  older verifier refuses a newer one (exit 3). Tests pin this against the published manifests. The
  scripts and the release check remain experimental.
