---
section: Added
---

- **Airflow operators say whether a capsule was persisted (experimental).** The reference of
  `NovaCaptureOperator` in `integrations/airflow/` carries `archive`: `ARCHIVED` after the capsule
  was flushed and read back, otherwise `UNKNOWN`. `NovaVerifyOperator` compares the digest again
  and, with `require_archived=True`, fails on `UNKNOWN`. It does not upload or replicate the capsule.
