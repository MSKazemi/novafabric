---
section: Added
---

- **A capsule can name the system its run belongs to (experimental).** `nova capture --system-id`,
  `NOVAFABRIC_SYSTEM_ID` or `@agent(system_id=...)` records the optional `system_id` field of
  `capsule.yaml`. Framework adapter capsules take it from the environment variable. It is never
  inferred. Releases without the field refuse such a capsule in `nova validate`.
