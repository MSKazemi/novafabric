---
section: Added
---

- **Airflow evidence can name its deployment (experimental).** `deployment="..."` on
  `NovaCaptureOperator` and `NovaVerifyOperator`, and on the receipt, gate, OpenLineage and MLflow
  readers, keeps two deployments with the same DAG and run ids apart. A name on one side only is
  `UNKNOWN`, never a match. Correlation receipts carry it as an optional field.
