---
section: Fixed
---

- **A secret typed into an Airflow run id no longer reaches OpenLineage events (experimental).**
  `lineage.correlate` copied the DAG, run and task id into its run facet as they were. An id that
  looks like it holds a credential is now replaced by `[REDACTED]`.
