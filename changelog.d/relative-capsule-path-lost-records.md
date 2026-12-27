---
section: Fixed
---
- A relative capsule location (`nova capture -o <dir>`, or a relative `NOVAFABRIC_HOME` or
  `NOVAFABRIC_CAPSULE_DIR`) no longer loses every record when the captured program changes
  directory or starts a child in another one. The run showed success and the capsule had no
  model or tool calls and no `capture-health.json`. The path is now made absolute where
  capture starts, the SDK and adapters included, and so are the relative `NOVAFABRIC_*`
  paths a workload outside a container inherits; records that then cannot be written are
  counted in `capture-health.json`.
