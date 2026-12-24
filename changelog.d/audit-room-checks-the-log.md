---
section: Fixed
---

- **A change is refused, not only reported, when the audit log cannot take its entry.** The check before a
  change looked only for space. With an audit log path that is a directory, a pipe or a device, or a file that
  the user cannot read and write, the capsule was changed or deleted first and the entry failed afterwards.
  Now nothing is changed. This applies to every delete, `nova retention apply` and, experimental,
  `nova redact`, `nova migrate-schema`, `nova doctor --recover` and the commands that rewrite
  `capsule.yaml`. `NOVAFABRIC_AUDIT_LOG_PATH=/dev/null` never worked as a log, and is refused too.
