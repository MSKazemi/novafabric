---
section: Added
---

- **The Airflow comparison harness also measures processor time and gives each median a 95 %
  interval** (experimental, `integrations/airflow/compare/`). Processor time covers the program
  alone, the program under `nova capture` and `nova verify`, not Airflow's own processes. The
  published results of 2026-12-24 do not have these figures.
