---
section: Added
---

- **A script to check the Airflow operators and example on a real Airflow (experimental).**
  `integrations/airflow/live/check.py` installs Airflow 3.4.1 on a throwaway machine, runs
  synthetic DAGs and prints `PASS` or `FAIL` per check. It has not been run on a real Airflow yet.
