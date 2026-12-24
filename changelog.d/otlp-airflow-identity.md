---
section: Added
---

- **OTLP trace ingest keeps the Airflow task a call belongs to (experimental).** The DAG, run, task,
  map index and try that a model or tool span states are stored in the call record's
  `extensions["io.novafabric.airflow"]`, after a search for secrets. Before, they were dropped.
  Tested with spans made by hand from the provider's documentation, not with an export from Airflow.
