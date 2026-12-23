---
section: Security
---

- **An in-process capsule whose secret scan did not complete is no longer taken as scanned.**
  `@agent`, the framework adapters and OTLP ingest wrote `capsule.yaml` even then, so commands
  accepted the capsule and `nova doctor --recover` skipped it. No `capsule.yaml` is written now:
  commands refuse the capsule until `nova doctor --recover` redacts it. v0.122.0 and earlier
  releases can have left such a capsule: it has `metadata.finalization_error` in `capsule.yaml`
  and no `redaction-proof.json`. It is not detected, so check one before you share it.
