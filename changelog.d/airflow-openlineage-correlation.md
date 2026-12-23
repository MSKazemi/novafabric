---
section: Added
---

- **Join Airflow task tries to capsules for OpenLineage (experimental).** `lineage.correlate` in
  `integrations/airflow/` reads the detached receipts and returns, per try, the exporter's events
  for the capsule with a `novafabric_airflow` run facet, or `AMBIGUOUS` or `UNKNOWN`. It sends
  nothing and adds no run for the Airflow task.
