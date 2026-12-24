---
section: Added
---

- **Airflow evidence can name its deployment (experimental).** `deployment="..."` on
  `NovaCaptureOperator` and `NovaVerifyOperator`, and on the receipt, gate, OpenLineage and MLflow
  readers, keeps two deployments with the same DAG and run ids apart. A name on one side only is
  `UNKNOWN`, never a match. Correlation receipts get schema version 0.2.0 with this one optional
  field; 0.1.0 receipts are still read, but an older reader rejects 0.2.0, so update readers first.
