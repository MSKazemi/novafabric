---
section: Added
---

- **Experimental: one script for the Airflow version matrix.**
  `integrations/airflow/live/matrix.py` runs the live check once for each Python interpreter and
  writes the version table and logs. A run that did not fully pass is never reported as passed. It
  has not been run against a real Airflow yet.
