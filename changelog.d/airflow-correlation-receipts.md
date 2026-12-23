---
section: Added
---

- **Airflow operators can write a detached correlation receipt (experimental).** With
  `receipt_root`, `NovaCaptureOperator` in `integrations/airflow/` stores, outside the capsule,
  which task attempt produced it and the capsule digest. The receipt is unsigned and
  self-reported; `check_receipt` verifies the digest only. A receipt that cannot be written does
  not fail the task.
