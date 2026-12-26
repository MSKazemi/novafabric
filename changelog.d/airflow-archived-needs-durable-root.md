---
section: Changed
---

- **The Airflow operators report `ARCHIVED` only for a declared durable root** (experimental).
  `NovaCaptureOperator` answers `ARCHIVED` only with `durable_capsule_root=True` and after the capsule
  was flushed and read back. Otherwise it answers `UNKNOWN`, as on a Kubernetes `emptyDir`, so
  `NovaVerifyOperator` with `require_archived=True` now fails there.
