---
section: Security
---

- **A misspelt or unreadable setting is now refused instead of selecting the less safe behaviour.**
  Check these before you upgrade:
  - An unknown key in `novaseal.yaml` leaves captures unsealed, with a warning.
  - An unknown key under `tls`, `step_up` or `api_keys` in `server.yaml`, a near-miss of those
    names, or a boolean `NOVAFABRIC_SERVER_*` or `NOVA_TLS_ENABLED` value other than `1/true/yes/on`
    or `0/false/no/off`, stops the server.
  - An unknown key in `retention-policy.yaml`, or a `NOVA_AI_ACT_RETENTION_MONTHS` that is not a
    whole number from 0 to 1200, stops deletion or erasure. `nova pii erase` and `nova retention
    apply` now read that variable.
  - An unknown `NOVAFABRIC_FAIL_MODE` means `fail-closed`, and an unknown
    `NOVAFABRIC_CAPTURE_WIRE_RESPONSES` records no wire response bodies.
