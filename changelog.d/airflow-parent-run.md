---
section: Added
---

- **OpenLineage events of a capsule can point to the Airflow run (experimental).**
  `lineage.correlate(parent=lineage.ParentRun(...))` adds a `ParentRunFacet` with the run id and job
  you pass. NovaFabric does not compute or check them.
