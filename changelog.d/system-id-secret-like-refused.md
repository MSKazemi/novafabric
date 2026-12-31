---
section: Changed
---

- **A system identifier that looks like a secret is refused (experimental).** `nova capture
  --system-id`, `NOVAFABRIC_SYSTEM_ID` and `@agent(system_id=...)` do not accept a value the capsule
  would store redacted.
