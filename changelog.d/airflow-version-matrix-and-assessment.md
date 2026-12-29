---
section: Added
---

- **Experimental Airflow operators: a verified version matrix and a written boundary, security and
  licence assessment** (`integrations/airflow/README.md`, `ASSESSMENT.md`). The live check now fails
  on a DAG import error, records the installed Python, Airflow, Task SDK, provider, NovaFabric and
  MLflow versions in `versions.json`, and a test keeps the package on Airflow's public Task SDK only.
  The matrix lists only combinations that were run.
