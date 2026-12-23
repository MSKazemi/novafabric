---
section: Security
---

- **A misspelt or unreadable setting is now refused instead of selecting the less safe behaviour.**
  `NOVA_AI_ACT_RETENTION_MONTHS` that is not a whole number from 0 to 1200 stops an erasure
  (it used to become 6, or 0 for a negative number), and `nova pii erase` and
  `nova retention apply` now read the variable when `--retention-months` is not given (they used 6).
  An unknown key in `retention-policy.yaml` (`deletion_mod:`) makes the policy unreadable, so
  deletion is refused; remove or correct the key. A boolean `NOVAFABRIC_SERVER_*` or
  `NOVA_TLS_ENABLED` value other than `1/true/yes/on` or `0/false/no/off` stops the server
  (it used to read as false). An unknown `NOVAFABRIC_CAPTURE_WIRE_RESPONSES` value now records no
  wire response bodies.
