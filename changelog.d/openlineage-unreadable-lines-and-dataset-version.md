---
section: Fixed
---

- **The OpenLineage export says which lineage it left out, and sends the dataset version in the standard facet.**
  A line of `lineage.jsonl` that could not be read was skipped in silence, and a line with a field of the wrong type
  stopped the export. Such lines are now left out and counted: `nova lineage emit-openlineage` and `nova capture` warn
  on stderr, `GET /api/lineage/{run_id}/emit-openlineage` answers `skipped_lines`, and the dashboard panel shows the
  number. The exit code does not change. A consumed asset recorded as `name@version` now also has the OpenLineage
  `version` dataset facet (`datasetVersion`); the dataset name is unchanged.
