---
section: Added
---

- **A harness that compares what Airflow, OpenLineage and NovaFabric can answer after an
  incident (experimental, not run yet).** `integrations/airflow/compare/run.py` causes the same
  failure and retry on a real Airflow 3.4.1 for each, asks their stored data the same questions,
  scores the answers against what the program did, and measures time, bytes and set-up. The
  method and the cases that NovaFabric is expected to lose are in
  `integrations/airflow/compare/README.md`. There is no result yet.
