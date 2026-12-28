---
section: Fixed
---
- A relative capsule location (`nova capture -o <dir>`, or a relative `NOVAFABRIC_HOME` or
  `NOVAFABRIC_CAPSULE_DIR`) no longer loses every record when the captured program changes
  directory or starts a child in another one. The run showed success and the capsule had no
  model or tool calls and no `capture-health.json`. The path is now made absolute where
  capture starts, the SDK and adapters included, and a workload outside a container inherits
  absolute forms of `NOVAFABRIC_HOME`, `NOVAFABRIC_DB_PATH`, `NOVAFABRIC_EVIDENCE_DIR`,
  `NOVAFABRIC_METADATA_DB_PATH`, `NOVAFABRIC_SPOOL_DIR` and `NOVAFABRIC_URL_REGISTRY`.
  Records that then cannot be written are counted in `capture-health.json`. `nova capture`
  no longer prints `Capsule written` when the capsule directory was replaced or removed
  while the program ran.
