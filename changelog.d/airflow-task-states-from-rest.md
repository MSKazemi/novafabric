---
section: Added
---

- **The Airflow completeness gate can read the scheduler's own list (experimental).**
  `completeness.task_states` turns the task instance pages of Airflow's REST API into the input of
  `completeness.evaluate`. An incomplete or foreign listing gives `UNKNOWN`, never `PASS`. It makes
  no request itself.
