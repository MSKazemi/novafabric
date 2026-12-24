---
section: Fixed
---

- **The Airflow run facet names a schema that exists (experimental).** `_schemaURL` of the
  OpenLineage facet `novafabric_airflow` pointed to a domain that does not resolve, and `_producer` to
  one that is not registered. The schema is now a file in `integrations/airflow/schemas/`, and
  `_schemaURL` is its address on GitHub. No release contained the old addresses.
