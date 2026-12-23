---
section: Fixed
---

- **The completeness assertion reports the capture level of an imported capsule.** For an OTLP or
  test-report import, `nova evidence completeness` said `capture_level: unknown` although the capsule
  recorded one. It now reports the recorded level (for example `ingested-otlp`). Assertions signed
  earlier are unchanged and still verify.
