---
section: Fixed
---

- **The Airflow operators no longer call a capsule in memory archived (experimental).**
  `NovaCaptureOperator` reported `ARCHIVED` for a `capsule_root` on `tmpfs`, `ramfs` or a
  container's `overlay` layer, which are lost with the machine or container. It now reports
  `UNKNOWN`, so `NovaVerifyOperator(require_archived=True)` fails there.
