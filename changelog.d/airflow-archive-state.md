---
section: Added
---

- **Airflow operators say whether a capsule was persisted (experimental).** The reference of
  `NovaCaptureOperator` in `integrations/airflow/` carries `archive`: `ARCHIVED` after the capsule
  was flushed and read back, otherwise `UNKNOWN`, as on `tmpfs` or a container's own layer.
  `NovaVerifyOperator` compares the digest again and, with `require_archived=True`, fails on
  `UNKNOWN`. It does not upload or replicate the capsule.
- **The Airflow `evidence.check` answers `INVALID` or `MISSING` for a path that cannot be a path**
  (experimental), such as a loop of links, instead of raising an exception.
